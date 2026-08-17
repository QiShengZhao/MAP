"""ERP 领域事件影子对比工具（3A1-3 前置件）。

3A1-3 的范围是「两周影子期」的**调度**（定时跑、把两周内的偏差攒成报告落到
``docs/phase3/evidence/``）——那部分不在本任务（3A1-2）边界内，batch3A-plan
§3.2 明确把 3A1-3 列为独立任务。这里只交付对比算法本身：拿 outbox 表（PG，
唯一事实源，ADR-24）里一批已双写事件，跟 Kafka ``domain-events`` topic 侧
实际消费到的记录做逐条核对，产出报告 dict。真正把两条消费管线接起来（读
Kafka 侧的消费脚本/consumer group、跑两周、落报告文件）是 3A1-3 任务本体，
这里只接受调用方已经收集好的 ``kafka_records`` 作为输入——保持这个函数
纯、可测、不依赖真实 Kafka 连接。

用法示意（3A1-3 落地时的调用形态）::

    outbox_rows = await fetch_shadow_candidates(db, tenant_id=t,
                                                 since=start, until=end)
    kafka_records = [...]   # 消费脚本攒的 DOMAIN_EVENT_V1 解码结果
    report = compare_domain_events_shadow(outbox_rows, kafka_records)
    if not report["ok"]:
        ...  # 告警 / 落报告文件
"""
import json
from datetime import datetime
from typing import Any, Iterable

from sqlalchemy import select

from app.domain.erp_models import ErpOutboxEvent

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
    双写路径（``services/shop_erp/events.py``）认定"两边都发出去了"的口
    径，拿还没轮到 Kafka 的行来比对只会制造假阳性的"缺失"。

    真正驱动这个函数、把结果喂给 ``compare_domain_events_shadow()`` 的定时
    任务是 3A1-3 的范围，这里只提供取数这一步。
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
