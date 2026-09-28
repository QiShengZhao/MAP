"""采购供应商发货轨迹轮询。"""
import asyncio
from datetime import datetime
import logging

from sqlalchemy import select

from MAPstore.core.config import settings
from MAPstore.backend.domain.erp_models import ErpPurchaseOrder, ErpPurchaseShipment
from MAPstore.core import database as db_mod
from MAPstore.core.db_bindings import ERP
from MAPstore.backend.platform_services.carriers import (get_carrier_adapter,
                                            normalize_carrier_status)
from MAPstore.services.shop_erp.events import enqueue_event

log = logging.getLogger("shop_erp.purchase_tracking")


def _event_key(event: dict) -> tuple[str, str, str]:
    return (str(event.get("occurred_at") or ""),
            str(event.get("location") or ""),
            str(event.get("description") or ""))


async def poll_purchase_shipment(db, shipment_id: str, adapter=None) -> dict:
    shipment = await db.scalar(select(ErpPurchaseShipment).where(
        ErpPurchaseShipment.id == shipment_id))
    if not shipment:
        return {"status": "missing", "skipped": True}
    if shipment.status != "in_transit":
        return {"status": shipment.status, "skipped": True}
    adapter = adapter or get_carrier_adapter("17track")
    if not adapter or not adapter.enabled:
        shipment.last_error = "17TRACK is not configured"
        shipment.last_polled_at = datetime.utcnow()
        await db.commit()
        return {"status": shipment.status, "tracking_status": "",
                "disabled": True}
    number = shipment.track17_number or shipment.tracking_no
    try:
        data = await adapter.get_track_info([number])
        info = data.get(number) or {}
        raw_status = (getattr(info, "status", None) if not isinstance(info, dict)
                      else info.get("status")) or ""
        events = (getattr(info, "events", None) if not isinstance(info, dict)
                  else info.get("events")) or []
    except Exception as exc:  # noqa: BLE001
        shipment.last_polled_at = datetime.utcnow()
        shipment.last_error = str(exc)[:2000]
        await db.commit()
        raise
    known = {_event_key(event) for event in (shipment.tracking_events or [])}
    merged = list(shipment.tracking_events or [])
    added = 0
    for event in events:
        if not isinstance(event, dict):
            continue
        key = _event_key(event)
        if key in known:
            continue
        known.add(key)
        merged.append({"occurred_at": event.get("occurred_at", ""),
                       "location": event.get("location", ""),
                       "description": event.get("description", "")})
        added += 1
    shipment.tracking_events = merged
    shipment.tracking_status = normalize_carrier_status(raw_status)
    shipment.last_polled_at = datetime.utcnow()
    shipment.last_error = ""
    po = await db.scalar(select(ErpPurchaseOrder).where(
        ErpPurchaseOrder.tenant_id == shipment.tenant_id,
        ErpPurchaseOrder.id == shipment.purchase_order_id))
    if shipment.tracking_status == "delivered":
        shipment.status = "delivered"
        shipment.delivered_at = shipment.delivered_at or datetime.utcnow()
        if po and po.supplier_status == "shipped":
            po.supplier_status = "delivered"
        await enqueue_event(
            db, tenant_id=shipment.tenant_id,
            event_type="purchase.shipment.delivered",
            idempotency_key=f"purchase-shipment:{shipment.id}:delivered",
            aggregate_type="purchase_shipment", aggregate_id=shipment.id,
            payload={"po_id": shipment.purchase_order_id,
                     "shipment_id": shipment.id,
                     "tracking_no": shipment.tracking_no,
                     "status": "delivered", "source": "track17"})
    await db.commit()
    return {"status": shipment.status,
            "tracking_status": shipment.tracking_status,
            "events_added": added}


async def poll_purchase_shipments() -> int:
    async with db_mod.session_for(ERP) as db:
        ids = (await db.scalars(select(ErpPurchaseShipment.id).where(
            ErpPurchaseShipment.status == "in_transit"))).all()
    updated = 0
    for shipment_id in ids:
        try:
            result = await _poll_with_new_session(shipment_id)
            if result.get("tracking_status") or result.get("events_added"):
                updated += 1
        except Exception:  # noqa: BLE001
            log.exception("purchase tracking poll failed: %s", shipment_id)
    return updated


async def _poll_with_new_session(shipment_id: str) -> dict:
    async with db_mod.session_for(ERP) as db:
        return await poll_purchase_shipment(db, shipment_id)


async def purchase_tracking_loop() -> None:
    interval = max(settings.TRACK17_POLL_MINUTES, 5) * 60
    while True:
        try:
            await poll_purchase_shipments()
        except Exception:  # noqa: BLE001
            log.exception("purchase tracking loop failed")
        await asyncio.sleep(interval)
