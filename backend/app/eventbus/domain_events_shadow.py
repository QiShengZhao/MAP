"""ERP 领域事件影子对比工具 + 两周影子期调度（3A1-3）。

对比算法本身（``compare_domain_events_shadow``/``fetch_shadow_candidates``）
是纯函数/纯查询，不依赖真实 Kafka 连接，方便测试——这部分先于调度交付。
本文件下半部分（``domain_events_shadow_loop`` 起）补齐 3A1-3 的调度本体：
按周期跑一遍「消费一段时间窗口的 domain-events + 取同窗口的 outbox 候选 →
对比 → 落报告文件到 ``docs/phase3/evidence/``」，注册进
``app.scheduling.registry`` 作为 background job。

**两周墙钟对比不是本次交付的承诺**：真正跑满两周需要这个 job 在生产/
staging 持续挂着两周（batch3A-plan §3.2 的原始时间尺度）。本次交付的是
「机制」——job 能被打开、按周期真的跑、真的落报告——而不是伪造一份两周
跨度的报告。首次真机验证只覆盖几分钟窗口，报告里如实体现"候选数很少"，
不假装采样充分。

**窗口口径的已知局限**：``fetch_shadow_candidates`` 按 outbox 表的
``kafka_published_at`` 时间戳圈定窗口；Kafka 侧则按 ``domain-events-shadow``
消费组的位点"从上次提交处消费到当前"圈定窗口——两者是不同的时钟（DB
写入时间戳 vs Kafka 消费进度），不保证严格对应同一批事件。对影子对比这种
"发现系统性丢失/不一致"的审计用途，这个粗粒度窗口够用；不是逐事件级别
的实时比对保证。

用法示意（调度落地后的实际调用形态，见 ``run_domain_events_shadow_tick``）::

    outbox_rows = await fetch_shadow_candidates(db, tenant_id=t,
                                                 since=start, until=end)
    kafka_records = [...]   # 消费脚本攒的 DOMAIN_EVENT_V1 解码结果
    report = compare_domain_events_shadow(outbox_rows, kafka_records)
    if not report["ok"]:
        ...  # 告警 / 落报告文件
"""
import asyncio
import json
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable

from aiokafka import AIOKafkaConsumer
from sqlalchemy import select

from app.config import settings
from MAPstore.backend.domain.erp_models import ErpOutboxEvent
from app.eventbus.avro_serde import avro_decode
from app.eventbus.kafka_client import _security_kwargs
from app.infra import db as db_mod
from app.infra.db_bindings import CATALOG
from app.scheduling import registry

log = logging.getLogger("eventbus.domain_events_shadow")

# 逐条核对时用来判定"字段一致"的标量字段集合。event_id 本身不在这里——它
# 是用来配对两侧记录的键，不是被比较的字段。payload 单独处理（见
# _payload_equal）：outbox 侧是 dict，Kafka 侧（DOMAIN_EVENT_V1.payload）是
# JSON string，直接 == 比较永远为 False，不能塞进这个通用字段列表里。
SAMPLE_FIELDS: tuple[str, ...] = (
    "event_type", "tenant_id", "aggregate_type", "aggregate_id",
)


def _get(obj: Any, name: str) -> Any:
    """outbox_rows 既可能是 ErpOutboxEvent ORM 行，也可能是测试用的 dict——
    两种都要能读到同一个字段，不然每次测试都要现造一个假 ORM 对象。"""
    if isinstance(obj, dict):
        return obj.get(name)
    return getattr(obj, name, None)


def _as_dict(value: Any) -> Any:
    """outbox 侧 payload 是 dict；Kafka 侧（DOMAIN_EVENT_V1.payload，见
    bus.build_domain_event）序列化成了 JSON string。两边都容错解析一次，不
    假设调用方已经替我们对齐过类型。"""
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (json.JSONDecodeError, TypeError):
            return value
    return value


def _payload_equal(outbox_payload: Any, kafka_payload: Any) -> bool:
    return _as_dict(outbox_payload) == _as_dict(kafka_payload)


def compare_domain_events_shadow(
    outbox_rows: Iterable[Any],
    kafka_records: Iterable[dict],
    *,
    fields: tuple[str, ...] = SAMPLE_FIELDS,
    compare_payload: bool = True,
) -> dict:
    """核对 outbox 表（PG，唯一事实源）与 Kafka domain-events 侧消费到的记录。

    Args:
        outbox_rows: 一批 outbox 事件（应已限定 ``status='published'`` 且
            ``kafka_published_at`` 非空——尚未真正双写成功的行不该拿来比
            对，那是"还没轮到"，不是"漏了"，见 ``fetch_shadow_candidates``
            的选择口径）。可以是 ``ErpOutboxEvent`` 行，也可以是 dict（测
            试友好）。
        kafka_records: 同一批事件在 Kafka 侧消费到的记录，形如
            ``bus.build_domain_event()`` 的输出（至少含 ``event_id``）。
        fields: 逐条核对的标量字段集合，默认 ``SAMPLE_FIELDS``。
        compare_payload: 是否额外核对 payload 内容（默认核对）。

    Returns:
        报告 dict::

            {
                "total_outbox": int, "total_kafka": int,
                "matched": int,                      # 两侧都有且字段全部一致
                "missing_in_kafka": [event_id, ...],  # outbox 有、Kafka 没有
                "missing_in_outbox": [event_id, ...], # Kafka 有、outbox 没有
                "mismatched_fields": {
                    event_id: {field: (outbox_val, kafka_val)}
                },
                "ok": bool,   # 上面三类偏差全为空才 True
            }
    """
    outbox_by_id = {str(_get(row, "id")): row for row in outbox_rows}
    kafka_by_id = {str(rec["event_id"]): rec for rec in kafka_records}

    outbox_ids = set(outbox_by_id)
    kafka_ids = set(kafka_by_id)

    missing_in_kafka = sorted(outbox_ids - kafka_ids)
    missing_in_outbox = sorted(kafka_ids - outbox_ids)
    common = outbox_ids & kafka_ids

    mismatched: dict[str, dict[str, tuple]] = {}
    for eid in sorted(common):
        row = outbox_by_id[eid]
        rec = kafka_by_id[eid]
        diffs: dict[str, tuple] = {}
        for f in fields:
            outbox_val = _get(row, f)
            kafka_val = rec.get(f)
            if outbox_val != kafka_val:
                diffs[f] = (outbox_val, kafka_val)
        if compare_payload and not _payload_equal(_get(row, "payload"),
                                                   rec.get("payload")):
            diffs["payload"] = (_get(row, "payload"), rec.get("payload"))
        if diffs:
            mismatched[eid] = diffs

    matched = len(common) - len(mismatched)
    ok = not missing_in_kafka and not missing_in_outbox and not mismatched

    return {
        "total_outbox": len(outbox_ids),
        "total_kafka": len(kafka_ids),
        "matched": matched,
        "missing_in_kafka": missing_in_kafka,
        "missing_in_outbox": missing_in_outbox,
        "mismatched_fields": mismatched,
        "ok": ok,
    }


async def fetch_shadow_candidates(db, *, tenant_id: str = "",
                                  since: datetime | None = None,
                                  until: datetime | None = None,
                                  limit: int = 1000) -> list:
    """取一批"已经双写成功"的 outbox 行，给 ``compare_domain_events_shadow``
    用。只选 ``status='published'`` 且 ``kafka_published_at`` 非空——这是
    双写路径（``MAPstore/services/shop_erp/events.py``）认定"两边都发出去了"的口
    径，拿还没轮到 Kafka 的行来比对只会制造假阳性的"缺失"。

    真正驱动这个函数、把结果喂给 ``compare_domain_events_shadow()`` 的定时
    任务见下方 ``run_domain_events_shadow_tick``。
    """
    stmt = select(ErpOutboxEvent).where(
        ErpOutboxEvent.status == "published",
        ErpOutboxEvent.kafka_published_at.isnot(None))
    if tenant_id:
        stmt = stmt.where(ErpOutboxEvent.tenant_id == tenant_id)
    if since is not None:
        stmt = stmt.where(ErpOutboxEvent.kafka_published_at >= since)
    if until is not None:
        stmt = stmt.where(ErpOutboxEvent.kafka_published_at < until)
    stmt = stmt.order_by(ErpOutboxEvent.created_at).limit(limit)
    return list(await db.scalars(stmt))


# ------------------------------------------------------------- 调度本体（3A1-3）
#
# 独立消费组，不与 ``domain-events-bridge``（analytics.ingest.
# domain_events_bridge，3A2-6）、``event-archiver`` 共享位点——三者各自独立
# 重放 ``domain-events`` 原始 topic，互不影响。这里消费的是原始 Avro topic
# 而不是桥接出来的 ``domain-events-json``：影子对比要核对的是"生产者真正
# 发到 Kafka 的东西"，桥接 topic 已经是转发之后的产物，拿它来比对会把
# "桥接本身是否正确"这个问题也混进"双写是否正确"里，两个问题混在一起就
# 都说不清楚了。
SHADOW_GROUP = "domain-events-shadow"

# 单次 drain 的静默超时——同 ``domain_events_bridge.run_bridge_once`` 默认值
# 一致（15s 没有新消息就认为这一轮能拿到的都拿到了）。不做成 settings：调参
# 属于运维经验积累后再开放配置，同 event_archiver.BATCH_MAX_EVENTS 的既有
# 处理方式。
DRAIN_TIMEOUT_SEC = 15.0

# docs/phase3/evidence/ ——仓库根目录下同一份证据目录，3B 出口验收报告等
# 也落在这里（见 docs/phase3/evidence/2026-08-17-3b-exit-acceptance.md）。
EVIDENCE_DIR = Path(__file__).resolve().parent.parent.parent.parent / \
    "docs" / "phase3" / "evidence"

# 上一轮 tick 的窗口终点（进程内内存态，重启即丢——同 events.py
# ``_kafka_next_retry_at``、settler.py ``_fail_counts`` 等既有"窄通路"内存
# 态组件同一取舍）。首次 tick（值为 None）时窗口起点回退
# ``DOMAIN_EVENTS_SHADOW_INTERVAL_SEC`` 秒，不是回退到"有史以来"——避免
# 进程刚起来就去扫一个可能巨大的历史候选集。
_last_window_end: datetime | None = None


def _reset_for_tests() -> None:
    global _last_window_end
    _last_window_end = None


async def _drain_kafka(*, timeout_sec: float = DRAIN_TIMEOUT_SEC) -> list[dict]:
    """消费 ``domain-events`` 原始 topic（Avro，用生产同一份解码代码），
    独立消费组 ``SHADOW_GROUP``，手动提交。**只在整批全部解码完（不管
    单条解码成不成功）之后才提交位点**——单条解码失败只记日志跳过（不进
    DLQ：DLQ 是给"需要人工重放"的失败设计的，影子对比是只读审计，一条
    解不开的消息不影响审计本身的推进，进 DLQ 反而会跟 bridge/archiver
    的 DLQ 流混在一起制造噪音）。
    """
    consumer = AIOKafkaConsumer(
        settings.KAFKA_TOPIC_DOMAIN_EVENTS, bootstrap_servers=settings.KAFKA_BOOTSTRAP,
        group_id=SHADOW_GROUP, enable_auto_commit=False,
        auto_offset_reset="earliest", **_security_kwargs())
    await consumer.start()
    records: list[dict] = []
    try:
        while True:
            batch = await consumer.getmany(timeout_ms=int(timeout_sec * 1000))
            if not batch:
                break
            for _tp, msgs in batch.items():
                for m in msgs:
                    try:
                        records.append(await avro_decode(m.value))
                    except Exception:  # noqa: BLE001
                        log.warning("domain-events shadow decode failed, "
                                   "skipping")
        await consumer.commit()
    finally:
        await consumer.stop()
    return records


def _render_evidence_section(report: dict) -> str:
    ok_mark = "matched" if report["ok"] else "DRIFT"
    lines = [
        f"## {report['window_start']} -> {report['window_end']} [{ok_mark}]",
        "",
        f"- outbox candidates (kafka_published_at in window): "
        f"{report['total_outbox']}",
        f"- kafka records drained (group={SHADOW_GROUP}): "
        f"{report['total_kafka']}",
        f"- matched: {report['matched']}",
        f"- missing_in_kafka: {len(report['missing_in_kafka'])}",
        f"- missing_in_outbox: {len(report['missing_in_outbox'])}",
        f"- mismatched_fields: {len(report['mismatched_fields'])}",
    ]
    if report["missing_in_kafka"]:
        lines.append(f"- missing_in_kafka ids: {report['missing_in_kafka'][:20]}")
    if report["missing_in_outbox"]:
        lines.append(f"- missing_in_outbox ids: {report['missing_in_outbox'][:20]}")
    if report["mismatched_fields"]:
        lines.append("")
        lines.append("```json")
        lines.append(json.dumps(report["mismatched_fields"], ensure_ascii=False,
                                indent=2, default=str)[:4000])
        lines.append("```")
    lines.append("")
    return "\n".join(lines)


def _write_evidence_report(report: dict) -> Path:
    """落一段报告到当天的证据文件——同一天多次 tick 追加在同一个文件里
    （多个 section，各自带自己的窗口），不覆盖；跨天自动开新文件。这就是
    "两周影子期"在本次交付里的实际形态：机制持续跑，证据按天累积，两周
    后翻这个目录能看到 14 个左右的文件，而不是等两周攒一次性写一个大文件
    （进程随时可能重启，攒在内存里到两周后才落盘的方案在实践中不可靠）。
    """
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    date_str = datetime.utcnow().strftime("%Y-%m-%d")
    path = EVIDENCE_DIR / f"domain-events-shadow-{date_str}.md"
    section = _render_evidence_section(report)
    if path.exists():
        with path.open("a", encoding="utf-8") as f:
            f.write("\n" + section)
    else:
        header = (
            "# domain-events 影子对比报告（3A1-3）\n\n"
            "outbox 表（PG，唯一事实源，ADR-24）与 Kafka `domain-events` "
            "topic 实际消费到的记录逐条核对。每个 tick 落一段，同一天的多"
            "次运行追加在同一个文件里；窗口口径的已知局限见 "
            "`app/eventbus/domain_events_shadow.py` 模块 docstring。\n\n"
        )
        with path.open("w", encoding="utf-8") as f:
            f.write(header + section)
    return path


async def run_domain_events_shadow_tick(*, now: datetime | None = None
                                        ) -> dict | None:
    """跑一轮影子对比：flag 关闭时立即返回 ``None``，不连 Kafka、不查库、
    不写文件——同 ``event_archiver``/``outcome_settler``"关掉就是真关掉"
    纪律。"""
    if not settings.DOMAIN_EVENTS_SHADOW_REPORT_ENABLED:
        return None

    global _last_window_end
    now = now or datetime.utcnow()
    window_start = _last_window_end or (
        now - timedelta(seconds=settings.DOMAIN_EVENTS_SHADOW_INTERVAL_SEC))
    window_end = now

    kafka_records = await _drain_kafka()
    async with db_mod.session_for(CATALOG) as db:
        outbox_rows = await fetch_shadow_candidates(
            db, since=window_start, until=window_end)

    report = compare_domain_events_shadow(outbox_rows, kafka_records)
    report["window_start"] = window_start.isoformat()
    report["window_end"] = window_end.isoformat()
    _write_evidence_report(report)
    _last_window_end = window_end

    from app.platform_services.pipeline_health import beat
    try:
        await beat("domain_events_shadow")
    except Exception:  # noqa: BLE001 —— 心跳失败不该打断已经完成的对比
        log.exception("domain events shadow heartbeat failed")
    return report


async def domain_events_shadow_loop() -> None:
    """常驻循环：``DOMAIN_EVENTS_SHADOW_INTERVAL_SEC``（默认 3600s）跑一轮。
    单轮失败不该杀死整个后台任务，外层 try/except 兜底、下一轮继续（同
    ``guard_metrics_loop``/``outcome_settler_loop`` 写法）。flag 关闭时
    退避到 30s 短周期空转，一旦运维开了 flag 能较快接上，不用等一个完整的
    生产周期（3600s）。"""
    while True:
        try:
            await run_domain_events_shadow_tick()
        except Exception:  # noqa: BLE001
            log.exception("domain events shadow tick failed")
        interval = settings.DOMAIN_EVENTS_SHADOW_INTERVAL_SEC \
            if settings.DOMAIN_EVENTS_SHADOW_REPORT_ENABLED else 30
        await asyncio.sleep(max(interval, 1))


def register() -> None:
    """挂进调度注册器（parallel-plan §3-4）。由
    ``app.scheduling.job_modules`` 在 import 时调用一次。"""
    registry.register(registry.Job(
        name="domain_events_shadow_report_timer", fn=domain_events_shadow_loop,
        kind="background"))


register()
