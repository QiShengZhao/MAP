"""ERP 领域事件 outbox：事务内落库，进程外可靠发布。"""
import json
import logging
from datetime import datetime, timedelta

from sqlalchemy import select, update

from app.domain.erp_models import ErpOutboxEvent
from app.infra import db as db_mod
from app.infra.db_bindings import CATALOG
from app.infra.redis_client import redis_client

log = logging.getLogger("shop_erp.outbox")


def _now() -> datetime:
    return datetime.utcnow()


# 信封版本（B8-2）。消费者按它决定怎么解——加字段不必升版本，**改字段含义或
# 删字段必须升**。没有这个号，下游只能靠 try/except 猜信封长什么样。
SCHEMA_VERSION = 1

# 重试耗尽后的终态（B8-6）。此前耗尽的行永久停在 "failed"，既不再被选中也没有
# 任何告警——事件就这么无声无息地不见了。分出独立终态才查得到、重投得了。
DEAD = "dead"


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
                        aggregate_type: str = "", aggregate_id: str = ""):
    """在当前业务事务中幂等写入事件。"""
    from app.infra.trace import get_trace_id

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
    async with db_mod.session_for(CATALOG) as db:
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
                from services.shop_erp.agent_dispatch import dispatch_event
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
    from app.infra.trace import get_trace_id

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


async def replay_event(db, event_id: str) -> bool:
    """把一条死信放回待发布队列；返回是否真的重投了。

    **只重置 attempts 与 available_at，不改 idempotency_key**：下游的去重仍然
    有效，重投一条已经被消费过的事件不会造成重复处理。清空 attempts 是必须的
    ——不清，它一进队列就又被 ``attempts < max_attempts`` 挡在外面。
    """
    event = await db.get(ErpOutboxEvent, event_id)
    if event is None or event.status != DEAD:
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
        import asyncio
        await asyncio.sleep(2)
