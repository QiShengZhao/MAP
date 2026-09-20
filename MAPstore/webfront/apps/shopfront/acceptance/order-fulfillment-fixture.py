"""Add deterministic multi-package facts to the isolated real Order database."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, "/Users/feifei/MAP/backend")
sys.path.insert(0, "/Users/feifei/MAP")
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from MAPstore.backend.domain.commerce_order_models import Order, OrderItem, Shipment, ShipmentItem, TrackingEvent


async def main():
    if len(sys.argv) != 5:
        raise SystemExit("usage: order-fulfillment-fixture.py SQLITE_ROOT VERIFIED_ORDER_ID ALL_DELIVERED_ORDER_ID EMPTY_ORDER_ID")
    root = Path(sys.argv[1])
    engine = create_async_engine(f"sqlite+aiosqlite:///{root / 'order.db'}")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    async with factory() as session:
        async def add_package(order_id, tenant_id, item_id, *, status, carrier, tracking_no, offset_days, description, location, qty=1):
            shipment = Shipment(
                tenant_id=tenant_id, order_id=order_id, carrier=carrier,
                tracking_no=tracking_no, status=status,
                shipped_at=now - timedelta(days=offset_days),
                delivered_at=(now - timedelta(days=max(0, offset_days - 1)) if status == "delivered" else None),
            )
            session.add(shipment)
            await session.flush()
            if item_id:
                session.add(ShipmentItem(tenant_id=tenant_id, shipment_id=shipment.id, order_item_id=item_id, qty=qty))
            session.add(TrackingEvent(
                tenant_id=tenant_id, shipment_id=shipment.id,
                occurred_at=now - timedelta(days=max(0, offset_days - 1)),
                location=location, description=description,
                event_fingerprint=hashlib.sha256(f"{shipment.id}:{description}".encode()).hexdigest(),
            ))

        async def order_context(order_id):
            order = await session.get(Order, order_id)
            if not order:
                raise RuntimeError(f"order not found: {order_id}")
            item = await session.scalar(select(OrderItem).where(OrderItem.order_id == order.id))
            return order, item.id if item else ""

        verified, verified_item = await order_context(sys.argv[2])
        await add_package(verified.id, verified.tenant_id, verified_item, status="shipped", carrier="DHL", tracking_no="DHL-T13-001", offset_days=4, description="Picked up by carrier", location="Los Angeles")
        await add_package(verified.id, verified.tenant_id, verified_item, status="delivered", carrier="UPS", tracking_no="", offset_days=2, description="Delivered to recipient", location="Los Angeles")
        await add_package(verified.id, verified.tenant_id, verified_item, status="exception", carrier="FedEx", tracking_no="FX-T13-003", offset_days=1, description="Delivery exception: address issue", location="Ontario")

        delivered, delivered_item = await order_context(sys.argv[3])
        await add_package(delivered.id, delivered.tenant_id, delivered_item, status="delivered", carrier="DHL", tracking_no="DHL-T13-004", offset_days=3, description="Delivered", location="Seattle")
        await add_package(delivered.id, delivered.tenant_id, delivered_item, status="delivered", carrier="UPS", tracking_no="UPS-T13-005", offset_days=1, description="Delivered", location="Seattle")
        await order_context(sys.argv[4])
        await session.commit()
    await engine.dispose()
    print(json.dumps({"verified": sys.argv[2], "all_delivered": sys.argv[3], "empty": sys.argv[4]}))


asyncio.run(main())
