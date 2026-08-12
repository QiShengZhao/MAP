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


async def enqueue_event(db, *, tenant_id: str, event_type: str,
                        idempotency_key: str, payload: dict,
                        aggregate_type: str = "", aggregate_id: str = ""):
    """在当前业务事务中幂等写入事件。"""
    bind = db.bind.dialect.name if db.bind else "postgresql"
    values = dict(tenant_id=tenant_id, event_type=event_type,
                  aggregate_type=aggregate_type, aggregate_id=aggregate_id,
                  idempotency_key=idempotency_key, payload=payload)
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
                    json.dumps({"id": event.id, "tenant_id": event.tenant_id,
                                "type": event.event_type,
                                "aggregate_type": event.aggregate_type,
                                "aggregate_id": event.aggregate_id,
                                "payload": event.payload}, default=str))
                event.status = "published"
                event.published_at = _now()
                event.last_error = ""
                published += 1
            except Exception as exc:  # noqa: BLE001
                event.status = "failed"
                event.available_at = _now() + timedelta(
                    seconds=min(3600, 2 ** min(event.attempts, 10)))
                event.last_error = str(exc)[:2000]
                log.warning("ERP outbox publish failed %s: %s", event.id, exc)
        await db.commit()
    return published


async def outbox_loop() -> None:
    while True:
        try:
            await publish_pending_events()
        except Exception:  # noqa: BLE001
            log.exception("ERP outbox loop failed")
        import asyncio
        await asyncio.sleep(2)
