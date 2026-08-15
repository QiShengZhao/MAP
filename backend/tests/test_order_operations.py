"""批次 D · D0/D1 订单操作审计与改址/改品服务。"""
import pytest
from sqlalchemy import select

from app.domain.models import Order, OrderItem, OrderOperation
from services.shop_order.order_operations import (
    ADDRESS_CHANGE, ITEM_REPLACE, change_order_address, record_order_operation,
    replace_order_item)

pytestmark = pytest.mark.asyncio

TENANT = "tenant-d0"


async def _order(db, status="pending_payment"):
    order = Order(tenant_id=TENANT, user_id="user1", order_no="D0-ORDER",
                  status=status,
                  subtotal_cents=1000, total_cents=1000)
    db.add(order)
    await db.flush()
    return order


async def _item(db, order, product_id="p1"):
    item = OrderItem(tenant_id=TENANT, order_id=order.id, product_id=product_id,
                     product_name=product_id, qty=2, original_qty=2,
                     unit_price_cents=1000)
    db.add(item)
    await db.flush()
    return item


async def test_change_address_records_audit(db_session):
    order = await _order(db_session)
    before = {"country": "US", "line1": "old"}
    order.address = before
    await db_session.flush()

    updated = await change_order_address(
        db_session, tenant_id=TENANT, order_id=order.id,
        address={"country": "CA", "line1": "new"}, reason="buyer request",
        actor_id="op1")

    assert updated.address["country"] == "CA"
    assert updated.change_reason == "buyer request"
    rows = (await db_session.scalars(select(OrderOperation).where(
        OrderOperation.order_id == order.id))).all()
    assert len(rows) == 1
    assert rows[0].operation == ADDRESS_CHANGE
    assert rows[0].before_json["address"]["country"] == "US"
    assert rows[0].after_json["address"]["country"] == "CA"


async def test_change_address_blocked_after_shipped(db_session):
    order = await _order(db_session, status="shipped")
    with pytest.raises(ValueError, match="before shipping"):
        await change_order_address(
            db_session, tenant_id=TENANT, order_id=order.id,
            address={"country": "CA"})


async def test_replace_item_sets_original_item_and_audit(db_session):
    order = await _order(db_session)
    item = await _item(db_session, order, product_id="old-product")
    changed = await replace_order_item(
        db_session, tenant_id=TENANT, order_id=order.id,
        order_item_id=item.id, replacement_product_id="new-product",
        reason="wrong variant", actor_kind="agent")

    assert changed.product_id == "new-product"
    assert changed.original_item_id == item.id
    rows = (await db_session.scalars(select(OrderOperation).where(
        OrderOperation.order_item_id == item.id))).all()
    assert len(rows) == 1
    assert rows[0].operation == ITEM_REPLACE
    assert rows[0].actor_kind == "agent"


async def test_unknown_operation_rejected(db_session):
    order = await _order(db_session)
    with pytest.raises(ValueError, match="unknown order operation"):
        await record_order_operation(
            db_session, tenant_id=TENANT, order_id=order.id,
            operation="not-real", before={}, after={})
