"""ERP -> Catalog inventory outbox consumer.

``stock_ops.atomic_adjust_stock`` owns the ERP inventory transaction and emits
``catalog.stock.adjust.requested`` into the ERP database.  This module is the
other half of that boundary: it consumes only committed outbox rows and asks
Catalog to apply the movement with the movement id as its idempotency key.

The generic ERP event publisher may race this consumer and change ``pending``
to ``published``. Both states are intentionally accepted here; stock
reconciliation must not depend on which worker wins the first claim. Once a
row is ``processed`` it is never selected again.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import asyncio
import logging

from sqlalchemy import select, update

from MAPstore.backend.domain.erp_models import ErpOutboxEvent
from MAPstore.core import database as db_mod
from MAPstore.core.db_bindings import ERP
from MAPstore.runtime.catalog_client import CommerceCatalogClient as CatalogClient, catalog_client

log = logging.getLogger("shop_erp.stock_sync")

EVENT_TYPE = "catalog.stock.adjust.requested"
PENDING_STATES = ("pending", "failed", "published")
STALE_PROCESSING_AFTER = timedelta(minutes=5)


def _now() -> datetime:
    return datetime.utcnow()


def _backoff(attempts: int) -> timedelta:
    return timedelta(seconds=min(3600, 2 ** min(max(attempts, 1), 10)))


async def _claim(db, *, limit: int, now: datetime) -> list[ErpOutboxEvent]:
    """Claim rows in one short ERP transaction before doing network I/O."""
    stale = (
        ErpOutboxEvent.event_type == EVENT_TYPE,
        ErpOutboxEvent.status == "processing",
        ErpOutboxEvent.locked_at.is_not(None),
        ErpOutboxEvent.locked_at < now - STALE_PROCESSING_AFTER,
    )
    await db.execute(update(ErpOutboxEvent).where(
        *stale, ErpOutboxEvent.attempts >= ErpOutboxEvent.max_attempts,
    ).values(status="dead", locked_at=None,
             last_error="worker lease expired after max attempts"))
    await db.execute(update(ErpOutboxEvent).where(
        *stale, ErpOutboxEvent.attempts < ErpOutboxEvent.max_attempts,
    ).values(status="failed", locked_at=None, available_at=now,
             last_error="worker lease expired"))

    rows = (await db.scalars(select(ErpOutboxEvent).where(
        ErpOutboxEvent.event_type == EVENT_TYPE,
        ErpOutboxEvent.status.in_(PENDING_STATES),
        ErpOutboxEvent.available_at <= now,
        ErpOutboxEvent.attempts < ErpOutboxEvent.max_attempts,
    ).order_by(ErpOutboxEvent.created_at)
      .limit(limit).with_for_update(skip_locked=True))).all()
    for event in rows:
        event.status = "processing"
        event.attempts += 1
        event.locked_at = now
    await db.commit()
    return rows


def _movement(event: ErpOutboxEvent) -> dict:
    payload = event.payload or {}
    movement_id = str(payload.get("movement_id") or event.aggregate_id or event.id)
    product_id = str(payload.get("product_id") or "")
    variant_id = str(payload.get("variant_id") or "")
    delta = int(payload.get("delta") or 0)
    if not product_id:
        raise ValueError("stock sync event missing product_id")
    return {"movement_id": movement_id, "product_id": product_id,
            "variant_id": variant_id, "delta": delta,
            "reason": str(payload.get("reason") or ""),
            "fulfill_reserved": bool(payload.get("fulfill_reserved", False))}


async def _finish_success(db, event: ErpOutboxEvent) -> None:
    event.status = "processed"
    event.locked_at = None
    event.last_error = ""
    event.published_at = event.published_at or _now()
    await db.commit()


async def _finish_failure(db, event: ErpOutboxEvent, exc: Exception) -> None:
    event.locked_at = None
    event.last_error = str(exc)[:2000]
    if event.attempts >= event.max_attempts:
        event.status = "dead"
    else:
        event.status = "failed"
        event.available_at = _now() + _backoff(event.attempts)
    await db.commit()


async def dispatch_pending_stock_sync(*, limit: int = 100, db=None,
                                      client=None) -> int:
    """Consume at most ``limit`` committed stock-sync outbox rows.

    ``db`` and ``client`` are optional injection points for worker tests. In
    production the default session is always the ERP logical database. A
    Catalog RPC is required: silently applying a remote movement to the ERP
    session would create two sources of truth and can double-ship inventory.
    """
    if limit < 1:
        return 0
    client = client or catalog_client
    if db is None:
        async with db_mod.session_for(ERP) as owned_db:
            return await dispatch_pending_stock_sync(limit=limit, db=owned_db,
                                                      client=client)

    rows = await _claim(db, limit=min(limit, 500), now=_now())
    processed = 0
    for event in rows:
        try:
            movement = _movement(event)
            if movement["delta"]:
                if getattr(client, "remote", True) is False:
                    raise RuntimeError("catalog RPC is required for stock sync")
                result = await client.adjust_stock_delta(
                    tenant_id=event.tenant_id,
                    product_id=movement["product_id"],
                    variant_id=movement["variant_id"],
                    delta=movement["delta"],
                    reason=movement["reason"],
                    fulfill_reserved=movement["fulfill_reserved"],
                    ref_id=f"catalog-stock:{movement['movement_id']}",
                    db=db,
                )
                if not result or not result.get("ok"):
                    raise RuntimeError("Catalog rejected stock movement")
            await _finish_success(db, event)
            processed += 1
        except Exception as exc:  # noqa: BLE001 - persisted for retry/alerting
            log.warning("Catalog stock sync failed event=%s attempt=%s: %s",
                        event.id, event.attempts, exc)
            await _finish_failure(db, event, exc)
    return processed


run_stock_sync = dispatch_pending_stock_sync


async def stock_sync_loop(interval: float = 2.0) -> None:
    """ERP-owned background loop; replicas coordinate through SKIP LOCKED."""
    while True:
        try:
            await dispatch_pending_stock_sync()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - keep worker alive; row errors persist
            log.exception("Catalog stock sync loop failed")
        await asyncio.sleep(interval)
