"""Durable ERP fulfillment saga coordinator.

The ERP and Order services have separate databases, so an HTTP call cannot be
part of the ERP transaction.  A fulfillment request is first committed as a
saga row.  The worker then commits the ERP stock movement, calls the
idempotent Order shipment RPC, and records each monotonic step.  A crash or a
timeout therefore resumes from the last committed step instead of relying on
an unsafe two-database commit window.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from MAPstore.core.database import session_for
from MAPstore.core.db_bindings import ERP
from MAPstore.backend.domain.erp_models import ErpFulfillmentBatch, ErpFulfillmentItem
from MAPstore.backend.domain.fulfillment_saga_models import (
    ErpFulfillmentSaga,
    ErpYunExpressBookingReceipt,
)
from MAPstore.services.shop_erp.order_client import erp_order_client
from MAPstore.services.shop_erp.stock_ops import atomic_adjust_stock
from MAPstore.services.shop_erp.carrier_refs import resolve_carrier_code

log = logging.getLogger("shop_erp.fulfillment_saga")

MAX_ATTEMPTS = 20
STALE_PROCESSING_AFTER = timedelta(minutes=5)


def _now() -> datetime:
    return datetime.utcnow()


def movement_ref(*, order_id: str, order_item_id: str, product_id: str,
                 variant_id: str, operation_key: str) -> str:
    """Build a movement key that cannot alias two lines or variants."""
    return (f"{order_id}:{operation_key}:{order_item_id}:{product_id}:"
            f"{variant_id}:fulfill_out")


async def enqueue_fulfillment_saga(
        db, *, tenant_id: str, batch_id: str, order_id: str,
        operation_key: str, warehouse_id: str, carrier: str,
        tracking_no: str, items: list[dict]) -> ErpFulfillmentSaga:
    """Persist one idempotent order shipment intent in the ERP database."""
    existing = await db.scalar(select(ErpFulfillmentSaga).where(
        ErpFulfillmentSaga.operation_key == operation_key))
    if existing:
        # A YunExpress booking intent is committed before remote I/O.  Once a
        # real provider tracking number exists, the *explicit* ship path fills
        # in the remaining local saga payload and moves it to pending.  A
        # booked label must never cause inventory movement or a storefront
        # shipment on its own; operators still have a provider-cancel window.
        if (existing.status in {"booking", "booking_succeeded"}
                and not existing.items and tracking_no.strip()):
            existing.tracking_no = tracking_no
            existing.items = list(items)
            existing.warehouse_id = warehouse_id
            existing.carrier = carrier
            existing.status = "pending"
            return existing
        if (existing.tracking_no != tracking_no
                or existing.items != items):
            raise ValueError("fulfillment operation already has a different payload")
        return existing
    saga = ErpFulfillmentSaga(
        tenant_id=tenant_id, batch_id=batch_id, order_id=order_id,
        operation_key=operation_key, warehouse_id=warehouse_id,
        carrier=carrier, tracking_no=tracking_no, items=items,
    )
    db.add(saga)
    try:
        await db.flush()
    except IntegrityError:
        # Two operator requests may race before either transaction commits.
        # The unique operation key is the authority; recover the winner rather
        # than surfacing a transient 500 or creating a second stock movement.
        await db.rollback()
        existing = await db.scalar(select(ErpFulfillmentSaga).where(
            ErpFulfillmentSaga.operation_key == operation_key))
        if existing and existing.tracking_no == tracking_no \
                and existing.items == items:
            return existing
        raise
    return saga


async def _mark_failure(db, saga_id: str, exc: Exception) -> None:
    """Retain a retryable failure without losing a committed stock step."""
    await db.rollback()
    saga = await db.get(ErpFulfillmentSaga, saga_id)
    if saga is None:
        return
    attempts = int(saga.attempts or 0)
    saga.status = "dead" if attempts >= MAX_ATTEMPTS else "failed"
    saga.locked_at = None
    saga.last_error = str(exc)[:2000]
    saga.available_at = _now() + timedelta(
        seconds=min(3600, 2 ** min(attempts, 10)))
    await db.commit()


async def _complete_batch(db, saga: ErpFulfillmentSaga) -> None:
    """Publish completion to ERP UI only after Order confirms the shipment."""
    rows = (await db.scalars(select(ErpFulfillmentItem).where(
        ErpFulfillmentItem.tenant_id == saga.tenant_id,
        ErpFulfillmentItem.batch_id == saga.batch_id,
        ErpFulfillmentItem.order_id == saga.order_id))).all()
    for row in rows:
        row.status = "shipped"
        row.tracking_no = saga.tracking_no
        row.shipped_at = row.shipped_at or _now()
    batch = await db.scalar(select(ErpFulfillmentBatch).where(
        ErpFulfillmentBatch.tenant_id == saga.tenant_id,
        ErpFulfillmentBatch.id == saga.batch_id))
    if batch:
        all_items = (await db.scalars(select(ErpFulfillmentItem).where(
            ErpFulfillmentItem.tenant_id == saga.tenant_id,
            ErpFulfillmentItem.batch_id == saga.batch_id))).all()
        if all_items and all(row.status == "shipped" for row in all_items):
            batch.status = "shipped"
        elif any(row.status == "shipped" for row in all_items):
            batch.status = "partial"
        batch.updated_at = _now()


async def _shipment_tracking_for_saga(
        db, saga: ErpFulfillmentSaga, carrier: str) -> str:
    """Return the only tracking number allowed to reach Order shipment RPC.

    YunExpress labels may be created before an explicit handover.  Once that
    path is used, the immutable ERP booking receipt is the authority for the
    provider-issued tracking number; a changed saga field must never be sent
    to the shopper-facing Order service.  Other carriers keep the established
    manual shipment path.
    """
    if carrier != "yunexpress":
        return saga.tracking_no
    receipt = await db.scalar(select(ErpYunExpressBookingReceipt).where(
        ErpYunExpressBookingReceipt.tenant_id == saga.tenant_id,
        ErpYunExpressBookingReceipt.saga_id == saga.id,
    ).with_for_update())
    if receipt is None:
        raise RuntimeError("YunExpress fulfillment lacks immutable booking receipt")
    if (receipt.provider != "yunexpress"
            or receipt.batch_id != saga.batch_id
            or receipt.order_id != saga.order_id
            or not receipt.tracking_no
            or receipt.tracking_no != saga.tracking_no):
        raise RuntimeError("YunExpress booking receipt conflicts with fulfillment saga")
    return receipt.tracking_no


async def process_fulfillment_saga(db, saga_id: str) -> bool:
    """Advance one claimed saga; return whether it reached completion."""
    saga = await db.get(ErpFulfillmentSaga, saga_id)
    if saga is None or saga.status == "completed":
        return False
    items = list(saga.items or [])
    # Resolve and validate the carrier evidence before any inventory movement.
    # A malformed or missing booking receipt must leave stock untouched so an
    # operator can reconcile the real carrier state first.
    carrier = await resolve_carrier_code(db, saga.tenant_id, saga.carrier)
    shipment_tracking = await _shipment_tracking_for_saga(db, saga, carrier)
    if not saga.stock_applied:
        from MAPstore.services.shop_erp.sale_fulfillment import validate_fulfillment_goods
        detail = await erp_order_client.order_detail(saga.order_id, saga.tenant_id, db=db)
        await validate_fulfillment_goods(db, saga.tenant_id, detail, saga.carrier,
            {item.get("order_item_id") for item in items})
        for item in items:
            await atomic_adjust_stock(
                db, saga.tenant_id, saga.warehouse_id,
                str(item.get("product_id") or ""),
                str(item.get("variant_id") or ""),
                -int(item.get("qty") or 0), "fulfill_out",
                "打单发货", ref_id=movement_ref(
                    order_id=saga.order_id,
                    order_item_id=str(item.get("order_item_id") or ""),
                    product_id=str(item.get("product_id") or ""),
                    variant_id=str(item.get("variant_id") or ""),
                    operation_key=saga.operation_key),
                # Catalog remains the stock authority.  This durable outbox
                # step consumes a checkout reservation (or the legacy
                # unreserved remainder) only after ERP has recorded the
                # movement intent.
                sync_catalog=True)
        saga.stock_applied = True
        saga.status = "stock_applied"
        saga.locked_at = None
        saga.last_error = ""
        await db.commit()

    if not saga.order_shipment_applied:
        payload = {
            "order_id": saga.order_id, "carrier": carrier,
            "tracking_no": shipment_tracking,
            "warehouse_id": saga.warehouse_id,
            "items": [{"order_item_id": str(item.get("order_item_id") or ""),
                        "qty": int(item.get("qty") or 0),
                        "warehouse_id": saga.warehouse_id}
                       for item in items],
        }
        shipment = await erp_order_client.create_shipment(
            saga.tenant_id, payload, db=db)
        shipment_id = str((shipment or {}).get("id") or "").strip()
        if not shipment_id:
            raise RuntimeError("Order shipment response missing immutable id")
        if (saga.order_shipment_id
                and saga.order_shipment_id != shipment_id):
            raise RuntimeError("Order shipment id conflicts with fulfillment saga")
        saga.order_shipment_id = shipment_id
        saga.order_shipment_applied = True

    saga.status = "completed"
    saga.locked_at = None
    saga.last_error = ""
    await _complete_batch(db, saga)
    await db.commit()
    return True


async def _claim(db, *, limit: int, now: datetime) -> list[ErpFulfillmentSaga]:
    """Claim rows before network I/O; stale leases are retryable."""
    stale = now - STALE_PROCESSING_AFTER
    await db.execute(update(ErpFulfillmentSaga).where(
        ErpFulfillmentSaga.status == "processing",
        ErpFulfillmentSaga.locked_at < stale,
    ).values(status="failed", locked_at=None, available_at=now,
             last_error="stale processing lease recovered"))
    rows = (await db.scalars(select(ErpFulfillmentSaga).where(
        ErpFulfillmentSaga.status.in_((
            "pending", "failed", "stock_applied")),
        ErpFulfillmentSaga.available_at <= now,
        ErpFulfillmentSaga.attempts < MAX_ATTEMPTS,
    ).with_for_update(skip_locked=True).order_by(
        ErpFulfillmentSaga.created_at).limit(limit))).all()
    for row in rows:
        row.status = "processing"
        row.attempts = int(row.attempts or 0) + 1
        row.locked_at = now
    await db.commit()
    return rows


async def dispatch_pending_fulfillment_sagas(*, limit: int = 20,
                                             db=None) -> int:
    """Claim and advance committed fulfillment intents with retries."""
    if db is None:
        async with session_for(ERP) as owned:
            return await dispatch_pending_fulfillment_sagas(limit=limit,
                                                            db=owned)
    rows = await _claim(db, limit=limit, now=_now())
    completed = 0
    for row in rows:
        try:
            if await process_fulfillment_saga(db, row.id):
                completed += 1
        except Exception as exc:  # noqa: BLE001 — durable retry state
            await _mark_failure(db, row.id, exc)
            log.exception("fulfillment saga failed id=%s attempt=%s",
                          row.id, row.attempts)
    return completed


async def fulfillment_saga_loop(interval: float = 2.0) -> None:
    while True:
        try:
            await dispatch_pending_fulfillment_sagas()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — next tick retries
            log.exception("fulfillment saga loop failed")
        await asyncio.sleep(interval)
