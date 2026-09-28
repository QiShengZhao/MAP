"""批次 D · D3 库存完整性：预售 / 缺货登记 / 批次 FIFO。"""
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from MAPstore.backend.domain.d3_inventory_integrity import (
    ErpBackorder, ErpInventoryLot, ErpPresaleWindow)
from MAPstore.backend.domain.erp_models import ErpOutboxEvent
from MAPstore.services.shop_erp.inventory_integrity import (
    allocate_lot_fifo, is_sellable_now, register_backorder,
    set_presale_window)
from MAPstore.services.shop_erp.stock_ops import InsufficientStockError

pytestmark = pytest.mark.asyncio

TENANT = "tenant-d3"


async def test_presale_window_gates_sellable(db_session):
    now = datetime.utcnow()
    await set_presale_window(
        db_session, tenant_id=TENANT, product_id="p1",
        starts_at=now + timedelta(days=1), ends_at=now + timedelta(days=2))
    assert await is_sellable_now(db_session, tenant_id=TENANT,
                                 product_id="p1") is False
    await set_presale_window(
        db_session, tenant_id=TENANT, product_id="p2",
        starts_at=now - timedelta(days=1), ends_at=now + timedelta(days=1))
    assert await is_sellable_now(db_session, tenant_id=TENANT,
                                 product_id="p2") is True


async def test_backorder_registers_and_emits_event(db_session):
    row = await register_backorder(
        db_session, tenant_id=TENANT, product_id="p1", qty=2,
        user_id="u1")
    assert row.status == "pending"
    outbox = (await db_session.scalars(select(ErpOutboxEvent).where(
        ErpOutboxEvent.tenant_id == TENANT,
        ErpOutboxEvent.event_type == "inventory.backorder"))).all()
    assert len(outbox) == 1


async def test_lot_fifo_allocates_oldest_expiry_first(db_session):
    now = datetime.utcnow()
    late = ErpInventoryLot(
        tenant_id=TENANT, product_id="p1", lot_no="LATE", qty=5,
        expires_at=now + timedelta(days=10), received_at=now)
    early = ErpInventoryLot(
        tenant_id=TENANT, product_id="p1", lot_no="EARLY", qty=5,
        expires_at=now + timedelta(days=2), received_at=now)
    db_session.add_all([late, early])
    await db_session.flush()

    allocated = await allocate_lot_fifo(
        db_session, tenant_id=TENANT, product_id="p1", variant_id="",
        qty=3, ref_id="ship-1")
    assert [row["lot_id"] for row in allocated] == [early.id]
    assert allocated[0]["qty"] == 3
    await db_session.refresh(early)
    assert early.locked_qty == 3


async def test_lot_fifo_insufficient_raises(db_session):
    with pytest.raises(InsufficientStockError):
        await allocate_lot_fifo(
            db_session, tenant_id=TENANT, product_id="p1", variant_id="",
            qty=1, ref_id="ship-2")
