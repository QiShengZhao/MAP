"""3A3-3 · 事件归档 job（batch3A-plan.md §5）。

消费 ``run-events`` + ``domain-events`` 两个 topic（独立消费组
``event-archiver``——不与 ``audit-writer``/``risk-consumer`` 共享位点，三者
各自独立重放，互不影响），按 ``(topic, env, tenant_id, 小时)`` 攒批，落
NDJSON 对象到
``map-raw/events/{env}/{tenant_id}/{topic}/{yyyy}/{mm}/{dd}/{HH}/{batch_id}.ndjson``
（``app.infra.lake.RAW_BUCKET``）。

**ADR-21 §6.6 修复（三期 3A 收尾清单第⑤项）**：攒批键新增 ``tenant_id``
一维，对象 key 也把它提到路径前段（紧跟 ``env``，与
``trajectory_archive.trajectory_key`` 的 ``trajectories/{env}/{tenant}/...``
同一段序）——此前按 ``(topic, env, 小时)`` 攒批时，同一个 NDJSON 对象会
混装这个 (topic, env, 小时) 组合下**全部**租户的事件行，路径里没有
tenant_id 段，"删除某租户的全部 Lake 数据"这个合规要求在 events/ 这条
前缀上因此做不到（只能整对象读出、按行过滤、重写，代价和出错面都远大于
前缀删除）。修复后每个 (topic, env, tenant_id, 小时) 组合独立成对象——
存量（修复前写入的旧布局对象）不会因为这次改动自动变身，需要一次性重写
迁移，见 ``app/infra/lake.py`` 的 ``migrate_legacy_event_objects()``。
代价：同样的事件总量会拆成更多、更小的对象（租户越分散，对象数越多）——
这是"按前缀删除、不需要读对象内容"这个合规能力的必要代价，是刻意取舍，
不是本次改动引入的意外性能回归。

**与既有消费者的关系**：``audit_consumer.py``（run-events→PG）、
``risk_consumer.py``（risk-metrics→规则引擎）都是独立 docker-compose 服务
（``python -m app.eventbus.xxx``，见 ``docker-compose.yml`` 里
``audit-writer``/``risk-consumer`` 两个 service）。本模块**没有**新增
compose service——docker-compose.yml 本波由 3A2 会话独占，不在本任务允许
改动的文件范围内。因此本模块改走另一条路：注册进
``app.scheduling.registry`` 的 background job，作为 API 进程内的一个
``asyncio`` 后台任务跑（``register()``，由 ``app.scheduling.job_modules``
在 import 时触发注册）。这意味着它的生命周期与 API 进程绑定，不是独立可
单独扩缩的消费者服务——与 audit-writer/risk-consumer 的部署形态不对称，
是本次任务边界约束下的产物，不是刻意的架构选择；如果之后要把它拆成独立
服务，只需要照抄 ``audit_consumer.py`` 底部的
``if __name__ == "__main__"`` 入口手法，再等 3A2 或后续批次把 compose
service 补上。

**攒批与提交位点的关系（durability 约束）**：``consumer.commit()``
只在"当前所有攒批桶都已经清空（成功落盘到 S3）"时才调用——不像
``audit_consumer.py`` 那样每个 flush 周期无条件提交。原因是本模块的攒批
桶按 ``(topic, env, tenant_id, 小时)`` 四元键分桶（ADR-21 §6.6 修复后新增
``tenant_id`` 这一维，见模块开头说明），同一次 ``getmany()`` 拉到的消息可能
分散进好几个桶，如果只有一部分桶达到阈值被 flush 就提交位点，另一部分还
没攒够的桶仍然只在内存里——进程这时崩溃，位点已经越过了那些内存里的消息，
它们既没有落进 S3 也不会被重新消费，这是"正在流失数据"（本批次 §1 准入
判据的第一优先级）在归档 job 上的具体形态。所以这里的规则很简单："只要
还有没落盘的桶，就不提交"；配合下面的 ``FLUSH_INTERVAL_SEC`` 兜底（桶存活
超过这个时长强制整体 flush，不等阈值），保证位点不会无限期卡住不前进。
代价是 crash-restart 场景下可能重复消费、产出重复事件（同一批消息落进了
两个不同的 ``batch_id`` 对象里）——这是刻意的"宁可重复，不可丢失"取舍，
离线归档层面的去重（按 event_id）留给下游消费这批 Parquet/NDJSON 的管道
去做，不在本模块内做。

**批量/对象大小参数**（见任务报告，这里只记参数本身）：
``BATCH_MAX_EVENTS``（单个小时桶攒够这么多条就立即 flush，不等超时）、
``FLUSH_INTERVAL_SEC``（单个小时桶存活超过这个时长就强制 flush，纵使远没
攒够 ``BATCH_MAX_EVENTS``）。两个都是模块级常量，不提升成 ``settings.*``
——同 ``audit_consumer.BATCH_SIZE``/``risk_consumer.BUCKET_TIMEOUT`` 的既有
处理方式一致，调参属于运维经验积累后再决定要不要开放配置，不是本任务能
预判的事。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from datetime import datetime, timezone

from aiokafka import AIOKafkaConsumer

from map_platform.config import settings
from agent.data.eventbus.bus import decode_value
from agent.data.eventbus.dlq import send_to_dlq
from agent.data.eventbus.kafka_client import _security_kwargs
from agent.scheduling import registry

log = logging.getLogger("eventbus.event-archiver")

GROUP = "event-archiver"

# 单个 (topic, env, 小时) 桶攒够这么多条事件就立即 flush，不等小时边界或
# 超时——避免高流量场景下单个对象膨胀过大（NDJSON 是纯文本，条数越多对象
# 越大，下游按对象增量扫描的粒度也越粗）。
BATCH_MAX_EVENTS = 5000
# 单个桶从第一条消息进桶算起，存活超过这个时长（无论攒了多少条）强制整体
# flush——防止低流量 topic/tenant 组合长期攒不满 BATCH_MAX_EVENTS，事件
# 迟迟落不了盘（内存态在进程重启前随时可能丢，见模块 docstring「攒批与
# 提交位点」一节）。
FLUSH_INTERVAL_SEC = 300.0


def event_archive_key(topic: str, env: str, tenant_id: str, when: datetime,
                      batch_id: str) -> str:
    """``events/{env}/{tenant_id}/{topic}/{yyyy}/{mm}/{dd}/{HH}/{batch_id}.ndjson``
    ——ADR-21 §6.6 修复后的布局，``env``/``tenant_id`` 在路径最前两段，与
    ``trajectory_archive.trajectory_key``（``trajectories/{env}/{tenant}/
    ...``）同一段序：两条 Lake 前缀因此能共用同一套"按 (env, tenant_id)
    枚举前缀"的删除逻辑（见 ``agent/intelligence/governance/deletion.py``），
    不需要在删除级联里对 events/ 和 trajectories/ 各写一套前缀拼接规则。
    ``topic`` 退到 tenant_id 之后——按租户删除时不需要知道要删哪些 topic，
    一个 ``events/{env}/{tenant_id}/`` 前缀已经覆盖该租户在这个 env 下的
    全部 topic。

    小时粒度对象：``when`` 应已经截到整点（见 ``_hour_bucket``），
    ``batch_id`` 保证同一小时内可以有多个对象（一个小时桶如果中途因为
    ``BATCH_MAX_EVENTS`` 被 flush 好几次，需要落好几个不同的对象，不能
    用小时本身当 key 的唯一后缀）。不带桶名前缀——桶名（
    ``app.infra.lake.RAW_BUCKET``）是 ``object_storage.put(..., bucket=)``
    的独立参数，同 ``trajectory_archive.trajectory_key`` 的既有约定。"""
    return (f"events/{env}/{tenant_id}/{topic}/{when:%Y}/{when:%m}/"
            f"{when:%d}/{when:%H}/{batch_id}.ndjson")


# events/ 对象缺失 tenant_id 时的哨兵前缀——两个 topic 的事件信封本应恒有
# tenant_id（run-events：``bus.build_run_event`` 的必填 kwarg；domain-events：
# DOMAIN_EVENT_V1 的必填字段，``bus.build_domain_event`` 用
# ``envelope.get("tenant_id") or ""`` 兜底），理论上不该触发这个分支，但
# 上游信封一旦出问题也不能让归档 job 用空字符串拼出
# ``events/prod//run-events/...`` 这种带双斜杠的脏路径、或把这条数据错记进
# 某个真实租户名下。命中这个分支本身是一个数据质量问题，只做旁路记录（见
# ``_extract_tenant_id`` 的 warning），不是本模块能替上游修的事。
UNASSIGNED_TENANT = "_unassigned"


def _extract_tenant_id(event: dict) -> str:
    """两个 topic 的事件信封都应恒有非空 ``tenant_id``（见
    ``UNASSIGNED_TENANT`` 常量的注释）。取不到合法非空字符串时退化到
    ``UNASSIGNED_TENANT`` 哨兵前缀，并记 warning——不静默把这类事件误记
    进某个真实租户的删除范围，也不让一条缺字段的脏事件挡住整批归档。"""
    tid = event.get("tenant_id")
    if isinstance(tid, str) and tid.strip():
        return tid
    log.warning("event missing tenant_id, archived under sentinel %r: "
               "event_id=%s event_type=%s", UNASSIGNED_TENANT,
               event.get("event_id"), event.get("event_type"))
    return UNASSIGNED_TENANT


def _extract_env(event: dict) -> str:
    """domain-events（DOMAIN_EVENT_V1）恒有 ``env`` 字段（3A0-3 起 schema
    自带 default "prod"）；run-events 只有在 ``EVENT_SCHEMA_V3_ENABLED``
    开启时才会带 ``env``（见 ``bus.build_run_event``）——生产目前仍是关闭
    状态（ADR-23 的部署前置尚未满足，见 batch3A-plan §2.3 验收记录），
    所以现网 run-events 事件多数没有这个键。缺失时按 "prod" 兜底，与
    ``trajectory_archive.archive_run(env="prod")``、``bus.build_run_event``
    里同一份 env 默认值保持一致，不是本模块另起的新默认。"""
    return event.get("env") or "prod"


def _event_time(topic: str, event: dict, msg_timestamp_ms: int) -> datetime:
    """确定事件归属的小时桶——优先用事件自带的业务时间戳，解析失败/缺失
    时回落 Kafka 消息本身的 broker 时间戳（``ConsumerRecord.timestamp``，
    ms），保证永远能分出一个桶，不会因为一条脏事件的时间字段挡住整批
    落盘（同归档主流程各处"缺失就降级，不阻断"的一贯纪律）。"""
    if topic == settings.KAFKA_TOPIC_RUN_EVENTS:
        ts_ms = event.get("ts_ms")
        if isinstance(ts_ms, (int, float)) and ts_ms > 0:
            return datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc)
    else:
        occurred_at = event.get("occurred_at")
        if occurred_at:
            try:
                dt = datetime.fromisoformat(occurred_at)
                return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
            except ValueError:
                pass
    return datetime.fromtimestamp(msg_timestamp_ms / 1000, tz=timezone.utc)


def _hour_bucket(when: datetime) -> datetime:
    return when.replace(minute=0, second=0, microsecond=0)


async def _flush_bucket(key: tuple[str, str, str, datetime],
                        lines: list[bytes]) -> None:
    """真正落盘一个 (topic, env, tenant_id, 小时) 桶。**故意不接住异常**——
    调用方（``_run_once`` 的主循环）靠这个函数是否抛异常来决定要不要提交
    位点（见模块 docstring「攒批与提交位点的关系」），接住了异常会让"落盘
    失败但位点照样推进"这种数据丢失路径悄悄发生，与本批次"正在流失数据
    优先级最高"的纪律相反。"""
    if not lines:
        return
    from agent.data import lake
    from map_platform.object_storage import object_storage

    topic, env, tenant_id, hour = key
    batch_id = f"{int(time.time() * 1000)}-{uuid.uuid4().hex[:8]}"
    obj_key = event_archive_key(topic, env, tenant_id, hour, batch_id)
    body = b"\n".join(lines) + b"\n"
    await lake.ensure_buckets((lake.RAW_BUCKET,))
    await object_storage.put(obj_key, body, mime="application/x-ndjson",
                             bucket=lake.RAW_BUCKET)
    log.info("archived %d events topic=%s env=%s tenant=%s hour=%s key=%s",
             len(lines), topic, env, tenant_id, hour.isoformat(), obj_key)


def _should_flush(buckets: dict, bucket_started: dict, now_mono: float) -> bool:
    if not buckets:
        return False
    if any(len(lines) >= BATCH_MAX_EVENTS for lines in buckets.values()):
        return True
    oldest = min(bucket_started.values())
    return now_mono - oldest > FLUSH_INTERVAL_SEC


async def _run_once() -> None:
    """一次完整的「连接 -> 消费 -> 断开」生命周期；任何未接住的异常都会让
    这个函数整体退出（``finally`` 里仍会尽力把内存中的桶落盘一次再退出），
    由外层 ``event_archiver_loop`` 接住、退避、重连——重连后从上一次成功
    提交的位点继续，天然衔接"未提交=未确认落盘"的语义。"""
    if not settings.EVENT_ARCHIVER_ENABLED:
        return

    consumer = AIOKafkaConsumer(
        settings.KAFKA_TOPIC_RUN_EVENTS, settings.KAFKA_TOPIC_DOMAIN_EVENTS,
        bootstrap_servers=settings.KAFKA_BOOTSTRAP,
        group_id=GROUP,
        enable_auto_commit=False,
        auto_offset_reset="earliest",
        max_poll_records=1000,
        **_security_kwargs(),
    )
    await consumer.start()
    log.info("event archiver started topics=%s,%s",
             settings.KAFKA_TOPIC_RUN_EVENTS, settings.KAFKA_TOPIC_DOMAIN_EVENTS)

    buckets: dict[tuple[str, str, str, datetime], list[bytes]] = {}
    bucket_started: dict[tuple[str, str, str, datetime], float] = {}
    pending_commit = False
    last_beat = 0.0
    try:
        while True:
            now_mono = time.monotonic()
            if now_mono - last_beat > 30:
                from agent.platform_services.pipeline_health import beat
                await beat("event-archiver")
                last_beat = now_mono

            batch = await consumer.getmany(timeout_ms=1000, max_records=1000)
            for tp, msgs in batch.items():
                for m in msgs:
                    try:
                        event = await decode_value(m.value, m.headers)
                        env = _extract_env(event)
                        tenant_id = _extract_tenant_id(event)
                        hour = _hour_bucket(
                            _event_time(tp.topic, event, m.timestamp))
                        key = (tp.topic, env, tenant_id, hour)
                        line = json.dumps(event, ensure_ascii=False).encode("utf-8")
                        buckets.setdefault(key, []).append(line)
                        bucket_started.setdefault(key, now_mono)
                    except Exception as e:
                        # 解码失败的单条消息进 DLQ，不拖累同批其余消息；
                        # 它也算"已处理"，位点该越过它，不能让一条坏消息
                        # 永久卡住整个消费组（同 audit_consumer/risk_consumer
                        # 既有纪律）。
                        await send_to_dlq(m, e, GROUP)
                    # 无论解码成功进桶、还是解码失败进 DLQ，这条消息都已经
                    # 被"处理"过（要么在内存桶里等落盘，要么已经转发到
                    # DLQ）——位点最终应该越过它，标记一下待提交。真正提交
                    # 的时机仍然受下面 `pending_commit and not buckets` 那行
                    # 把关，不会在桶还没落盘时就提交。
                    pending_commit = True

            now_mono = time.monotonic()
            if _should_flush(buckets, bucket_started, now_mono):
                for key, lines in list(buckets.items()):
                    await _flush_bucket(key, lines)
                buckets.clear()
                bucket_started.clear()

            if pending_commit and not buckets:
                await consumer.commit()
                pending_commit = False
    finally:
        if buckets:
            for key, lines in list(buckets.items()):
                await _flush_bucket(key, lines)
            await consumer.commit()
        await consumer.stop()


async def event_archiver_loop() -> None:
    """常驻循环：flag 关闭时 ``_run_once`` 立即返回、原地空转（不建立
    Kafka 连接，同 ``outcome_settler``/``guard_metrics`` 的"关掉就是真关掉"
    纪律）；flag 打开后 ``_run_once`` 是一个理论上不返回的无限循环，只有
    异常（含解码失败之外的、真正未被接住的错误，比如 Kafka 断连、S3 落盘
    失败）会让它退出——退出后这里接住、记日志、退避重连。"""
    while True:
        try:
            await _run_once()
        except Exception:
            log.exception("event archiver crashed, restarting after backoff")
        await asyncio.sleep(5 if settings.EVENT_ARCHIVER_ENABLED else 30)


def register() -> None:
    """挂进调度注册器（parallel-plan §3-4）。由 ``app.scheduling.
    job_modules`` 在 import 时调用一次。"""
    registry.register(registry.Job(
        name="event_archiver_timer", fn=event_archiver_loop,
        kind="background"))


register()
