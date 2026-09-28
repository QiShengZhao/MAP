"""ERP 领域事件 outbox：事务内落库，进程外可靠发布。"""
import json
import logging
import os
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta

from sqlalchemy import select, update

from MAPstore.core.config import settings
from MAPstore.backend.domain.erp_models import ErpOutboxEvent
from MAPstore.runtime.domain_events import (
    KafkaProducerHolder, avro_encode, build_domain_event,
)
from MAPstore.core import database as db_mod
from MAPstore.core.db_bindings import ERP
from MAPstore.core.redis_client import redis_client

log = logging.getLogger("shop_erp.outbox")


def _now() -> datetime:
    return datetime.utcnow()


# 信封版本（B8-2）。消费者按它决定怎么解——加字段不必升版本，**改字段含义或
# 删字段必须升**。没有这个号，下游只能靠 try/except 猜信封长什么样。
SCHEMA_VERSION = 1

# 重试耗尽后的终态（B8-6）。此前耗尽的行永久停在 "failed"，既不再被选中也没有
# 任何告警——事件就这么无声无息地不见了。分出独立终态才查得到、重投得了。
DEAD = "dead"

SIGNAL_EVENT_TYPES = frozenset({"order.refunded", "order.cancelled", "price.changed"})


def load_signal_provenance_mapper(mapping: Mapping | None = None) -> Callable[[str], dict | None]:
    """Validate an opted-in owner map before any business event write.

    Inject this mapper into enqueue_event or reload the environment per enqueue.
    Absent mappings never imply an app/environment; old rows remain unchanged.
    """
    from MAPstore.services.shop_erp.connector_api import SignalScope, _unique_json_object
    try:
        if mapping is None:
            raw = os.environ.get("COMMERCE_SIGNAL_PROVENANCE", "")
            if not raw:
                mapping = {}
            else:
                if len(raw) > 128 * 1024:
                    raise ValueError
                mapping = json.loads(raw, object_pairs_hook=_unique_json_object)
        if not isinstance(mapping, Mapping):
            raise ValueError
        checked = {}
        for tenant, value in mapping.items():
            scope = SignalScope.model_validate(value)
            if tenant != scope.tenant_id:
                raise ValueError
            checked[tenant] = scope.model_dump()
    except (ValueError, TypeError):
        raise ValueError("invalid owner signal provenance mapping") from None
    return lambda tenant: dict(checked[tenant]) if tenant in checked else None


def _signal_payload(tenant_id: str, payload: dict, mapper: Callable | None) -> dict:
    from MAPstore.services.shop_erp.connector_api import SignalScope
    mapper = mapper if mapper is not None else load_signal_provenance_mapper()
    result = dict(payload)
    result.pop("signal_provenance", None)  # caller claims are not owner authority
    try:
        mapped = mapper(tenant_id)
        if mapped is not None:
            scope = SignalScope.model_validate(mapped)
            if scope.tenant_id != tenant_id:
                raise ValueError
            result["signal_provenance"] = scope.model_dump()
    except (ValueError, TypeError):
        raise ValueError("invalid owner signal provenance mapping") from None
    return result


def _agent_dispatch_enabled() -> bool:
    """Whether this process is allowed to materialize ERP Agent runs.

    The standalone shop-erp image deliberately does not contain the Agent
    runtime or ``agent_dispatch`` module.  Domain events still belong on the
    ERP Redis bus there; they must not become failed outbox rows merely because
    the optional Agent consumer is absent.  Empty/default role preserves the
    monolith behavior for existing deployments.
    """
    return (settings.SERVICE_ROLE or "").strip().lower() not in {"shop-erp", "erp"}


def build_envelope(event) -> dict:
    """发布到 Redis 的事件信封。

    ``ts`` 取 ``created_at``（事件**发生**的时刻），不是发布时刻：重试或积压时
    两者可能差几小时，用发布时刻会让下游的时序推断全错。
    """
    created = getattr(event, "created_at", None)
    return {
        "id": event.id,
        "tenant_id": event.tenant_id,
        "type": event.event_type,
        "schema_version": SCHEMA_VERSION,
        "ts": created.isoformat() if created else "",
        "trace_id": getattr(event, "trace_id", "") or "",
        "aggregate_type": event.aggregate_type,
        "aggregate_id": event.aggregate_id,
        "payload": event.payload,
    }


async def enqueue_event(db, *, tenant_id: str, event_type: str,
                        idempotency_key: str, payload: dict,
                        aggregate_type: str = "", aggregate_id: str = "",
                        signal_provenance_mapper: Callable | None = None):
    """在当前业务事务中幂等写入事件。"""
    from MAPstore.core.trace import get_trace_id

    if event_type in SIGNAL_EVENT_TYPES:
        payload = _signal_payload(tenant_id, payload, signal_provenance_mapper)

    bind = db.bind.dialect.name if db.bind else "postgresql"
    values = dict(tenant_id=tenant_id, event_type=event_type,
                  aggregate_type=aggregate_type, aggregate_id=aggregate_id,
                  idempotency_key=idempotency_key, payload=payload,
                  trace_id=get_trace_id())
    if bind == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    elif bind == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
    else:
        event = await db.scalar(select(ErpOutboxEvent).where(
            ErpOutboxEvent.tenant_id == tenant_id,
            ErpOutboxEvent.idempotency_key == idempotency_key))
        if event:
            return event
        event = ErpOutboxEvent(**values)
        db.add(event)
        return event
    stmt = insert(ErpOutboxEvent).values(**values).on_conflict_do_nothing(
        index_elements=["tenant_id", "idempotency_key"])
    await db.execute(stmt)
    return await db.scalar(select(ErpOutboxEvent).where(
        ErpOutboxEvent.tenant_id == tenant_id,
        ErpOutboxEvent.idempotency_key == idempotency_key))


async def publish_pending_events(limit: int = 100) -> int:
    """发布到 Redis；失败按指数退避，服务重启后可继续恢复。"""
    published = 0
    async with db_mod.session_for(ERP) as db:
        now = _now()
        await db.execute(update(ErpOutboxEvent).where(
            ErpOutboxEvent.status == "processing",
            ErpOutboxEvent.locked_at < now - timedelta(minutes=5)
        ).values(status="pending", locked_at=None, available_at=now))
        rows = (await db.scalars(select(ErpOutboxEvent).where(
            ErpOutboxEvent.status.in_(["pending", "failed"]),
            ErpOutboxEvent.available_at <= now,
            ErpOutboxEvent.attempts < ErpOutboxEvent.max_attempts)
            .with_for_update(skip_locked=True)
            .order_by(ErpOutboxEvent.created_at).limit(limit))).all()
        for event in rows:
            event.status = "processing"
            event.attempts += 1
            event.locked_at = now
            try:
                if _agent_dispatch_enabled():
                    from MAPstore.services.shop_erp.agent_dispatch import dispatch_event
                    agent_run_id = await dispatch_event(db, event)
                    if agent_run_id:
                        event.payload = {**(event.payload or {}),
                                         "agent_run_id": agent_run_id}
                await redis_client.publish(
                    f"erp:events:{event.tenant_id}",
                    json.dumps(build_envelope(event), default=str))
                event.status = "published"
                event.published_at = _now()
                event.last_error = ""
                published += 1
                if settings.COMMERCE_KAFKA_ENABLED:
                    # Kafka sink（3A1-2）：独立 try/except，绝不并入下面
                    # Redis/dispatch 的失败处理——Kafka 抖动不该把一条已经
                    # 成功发布到 Redis 的事件误判成需要退避重试的 Redis
                    # 失败。kafka_published_at 是它唯一的落点，失败时留空,
                    # 由 publish_pending_domain_events_to_kafka() 独立重试。
                    try:
                        await _publish_domain_event_to_kafka(event)
                        event.kafka_published_at = _now()
                        _kafka_fail_counts.pop(event.id, None)
                        _kafka_next_retry_at.pop(event.id, None)
                    except Exception as kexc:  # noqa: BLE001
                        log.warning("ERP outbox Kafka sink failed %s: %s",
                                    event.id, kexc)
                        _note_kafka_failure(event.id)
            except Exception as exc:  # noqa: BLE001
                event.last_error = str(exc)[:2000]
                if event.attempts >= event.max_attempts:
                    # 重试耗尽（B8-6）。此前这行会永久停在 "failed"：既不再被
                    # 选中（WHERE attempts < max_attempts），也没有任何告警——
                    # 事件无声无息地不见了，只有翻表才看得出来。
                    event.status = DEAD
                    log.error("ERP outbox event DEAD after %d attempts "
                              "%s type=%s tenant=%s: %s", event.attempts,
                              event.id, event.event_type, event.tenant_id, exc)
                else:
                    event.status = "failed"
                    event.available_at = _now() + timedelta(
                        seconds=min(3600, 2 ** min(event.attempts, 10)))
                    log.warning("ERP outbox publish failed %s: %s",
                                event.id, exc)
        await db.commit()
    return published


# ------------------------------------------------------------ Kafka sink (3A1-2)
# 领域事件到 Kafka domain-events topic 的双写。设计约束（batch3A-plan §3.3，
# ADR-24）：PG outbox 表仍是唯一事实源，Kafka 只是传输——Kafka 失败绝不能
# 反过来影响 Redis 路径的状态机（status/attempts/available_at 只服务
# Redis，上面 publish_pending_events() 的 Redis 分支一行未改）。
#
# 重试退避状态是进程内存态，不落库：本任务边界只许 ErpOutboxEvent 加
# kafka_published_at 一列，装不下每行的失败计数/下次重试时刻。退避形状复用
# Redis 路径同一公式（``min(3600, 2 ** min(n, 10))``）。进程重启相当于退避
# 清零——对「终将发出」的领域事件语义无害，比因退避状态丢失而永久卡住更
# 安全。
_kafka_fail_counts: dict[str, int] = {}
_kafka_next_retry_at: dict[str, datetime] = {}


def _note_kafka_failure(event_id: str) -> None:
    fails = _kafka_fail_counts.get(event_id, 0) + 1
    _kafka_fail_counts[event_id] = fails
    _kafka_next_retry_at[event_id] = _now() + timedelta(
        seconds=min(3600, 2 ** min(fails, 10)))


async def _publish_domain_event_to_kafka(event) -> None:
    """把一条 outbox 事件编码为 DOMAIN_EVENT_V1 并发到 Kafka。

    只做编码 + 发送，不碰 event 的任何 Redis 路径字段——调用方负责在成功时
    写 ``kafka_published_at``，失败时记录重试状态。``event_id`` 取 outbox
    行 id（``build_domain_event`` 强制要求非空，下游 audit 幂等/Doris 去重/
    结算消费都靠它）。
    """
    envelope = build_envelope(event)
    record = build_domain_event(envelope)
    value = await avro_encode(record)
    producer = await KafkaProducerHolder.get()
    await producer.send_and_wait(
        settings.COMMERCE_KAFKA_TOPIC_DOMAIN_EVENTS,
        value=value,
        key=event.tenant_id.encode(),
        headers=[("content-type", b"avro"),
                 ("event-id", record["event_id"].encode())],
    )


async def publish_pending_domain_events_to_kafka(limit: int = 100) -> int:
    """Kafka sink 的独立重试通路。

    与 ``publish_pending_events()`` 的 Redis 选择条件
    （``status IN ('pending', 'failed')``）互不相交——本函数只选
    ``status == 'published'`` 且 ``kafka_published_at IS NULL`` 的行，同一行
    不会被两个函数同时处理，不存在竞态。覆盖两类场景：上面双写在同一轮里
    失败、需要下一轮重试；以及 flag 从关到开之后的历史积压（那些事件早就
    Redis 发布过，Kafka 从未追上）。
    """
    if not settings.COMMERCE_KAFKA_ENABLED:
        return 0
    sent = 0
    now = _now()
    async with db_mod.session_for(ERP) as db:
        rows = (await db.scalars(select(ErpOutboxEvent).where(
            ErpOutboxEvent.status == "published",
            ErpOutboxEvent.kafka_published_at.is_(None))
            .with_for_update(skip_locked=True)
            .order_by(ErpOutboxEvent.created_at).limit(limit))).all()
        for event in rows:
            next_at = _kafka_next_retry_at.get(event.id)
            if next_at is not None and next_at > now:
                continue
            try:
                await _publish_domain_event_to_kafka(event)
                event.kafka_published_at = _now()
                _kafka_fail_counts.pop(event.id, None)
                _kafka_next_retry_at.pop(event.id, None)
                sent += 1
            except Exception as exc:  # noqa: BLE001
                _note_kafka_failure(event.id)
                log.warning("ERP outbox Kafka retry failed %s: %s",
                           event.id, exc)
        await db.commit()
    return sent


async def enqueue_price_changed(db, *, tenant_id: str, product_id: str,
                                old_cents: int, new_cents: int,
                                variant_id: str = "", currency: str = "",
                                source: str = "") -> None:
    """商品/规格价格变更事件（B8-5）。

    价格写入此前有 8 处、全部静默：运营手改、Agent 自动调价、汇率联动、批量
    导入……下游想知道「这个价什么时候变的、谁改的」只能查审计日志，而审计日志
    里没有旧值。

    **价格没变就不发**：批量保存会把整张表原样写一遍，逐行发事件等于每次保存
    刷屏几千条，真正的变更淹没在里面。

    幂等键带 ``trace_id``：同一次请求重试（或同一事务里重复调用）只入队一条，
    而「A 改成 B 再改回 A」是两次真实变更，各发各的。后台任务没有 trace 时退
    回用时间戳——那种场景下宁可多发也不要漏发。
    """
    from MAPstore.core.trace import get_trace_id

    old_c, new_c = int(old_cents or 0), int(new_cents or 0)
    if old_c == new_c:
        return
    stamp = get_trace_id() or _now().isoformat()
    await enqueue_event(
        db, tenant_id=tenant_id, event_type="price.changed",
        idempotency_key=f"price:{product_id}:{variant_id}:{old_c}:{new_c}:{stamp}",
        aggregate_type="product", aggregate_id=product_id,
        payload={"product_id": product_id, "variant_id": variant_id,
                 "old_cents": old_c, "new_cents": new_c,
                 "currency": currency or "", "source": source or ""})


async def dead_letter_events(db, *, tenant_id: str = "",
                             limit: int = 100) -> list:
    """列出重试耗尽的事件（B8-6）。按最近失败在前。"""
    stmt = select(ErpOutboxEvent).where(ErpOutboxEvent.status == DEAD)
    if tenant_id:
        stmt = stmt.where(ErpOutboxEvent.tenant_id == tenant_id)
    return list(await db.scalars(
        stmt.order_by(ErpOutboxEvent.created_at.desc()).limit(limit)))


async def replay_event(db, event_id: str, *, tenant_id: str = "") -> bool:
    """把一条死信放回待发布队列；返回是否真的重投了。

    **只重置 attempts 与 available_at，不改 idempotency_key**：下游的去重仍然
    有效，重投一条已经被消费过的事件不会造成重复处理。清空 attempts 是必须的
    ——不清，它一进队列就又被 ``attempts < max_attempts`` 挡在外面。
    """
    event = await db.get(ErpOutboxEvent, event_id)
    if (event is None or event.status != DEAD
            or (tenant_id and event.tenant_id != tenant_id)):
        return False
    event.status = "pending"
    event.attempts = 0
    event.available_at = _now()
    event.locked_at = None
    return True


async def outbox_loop() -> None:
    while True:
        try:
            await publish_pending_events()
        except Exception:  # noqa: BLE001
            log.exception("ERP outbox loop failed")
        try:
            # Kafka 独立重试通路（3A1-2）：自己的 try/except，与上面 Redis
            # 主循环互不影响——它内部已经按 DOMAIN_EVENTS_KAFKA_ENABLED
            # 短路，flag 关时是一次几乎零成本的 no-op。
            await publish_pending_domain_events_to_kafka()
        except Exception:  # noqa: BLE001
            log.exception("ERP outbox Kafka retry loop failed")
        import asyncio
        await asyncio.sleep(2)
