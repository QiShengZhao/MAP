"""批次 D · D0/D1 订单操作审计与改址/改品服务。"""
import pytest
from sqlalchemy import select, update

from MAPstore.backend.domain.catalog_models import Product
from MAPstore.backend.domain.commerce_order_models import Order, OrderItem, OrderOperation
from MAPstore.services.shop_catalog.stock_operations import atomic_stock_swap
from MAPstore.services.shop_order.order_operations import (
    ADDRESS_CHANGE, ITEM_REPLACE, change_order_address, record_order_operation,
    merge_orders, replace_order_item, reship_order_item, split_order_item)
from MAPstore.runtime.catalog_client import catalog_client
from MAPstore.services.shop_catalog.snapshots import product_snapshot

pytestmark = pytest.mark.asyncio

TENANT = "tenant-d0"


@pytest.fixture
def catalog_authority(monkeypatch):
    """Provide the same Catalog-owned snapshots/stock boundary as production."""
    async def products_brief(ids, db=None):
        rows = (await db.scalars(select(Product).where(Product.id.in_(ids)))).all()
        return {row.id: type("CatalogProduct", (), product_snapshot(row))()
                for row in rows}

    async def variants_brief(ids, db=None):
        return {pid: [] for pid in ids}

    async def swap_stock(*, tenant_id, release_lines, deduct_lines,
                         idempotency_key, db=None):
        return await atomic_stock_swap(db, tenant_id, release_lines,
                                       deduct_lines, idempotency_key)

    async def adjust_stock(lines, *, tenant_id, idempotency_key="", db=None,
                           **kwargs):
        for line in lines:
            result = await db.execute(update(Product).where(
                Product.id == line["product_id"],
                Product.tenant_id == tenant_id,
                Product.stock >= line["qty"]).values(
                stock=Product.stock - line["qty"]))
            if result.rowcount != 1:
                return {"ok": False}
        return {"ok": True}

    monkeypatch.setattr(catalog_client, "products_brief", products_brief)
    monkeypatch.setattr(catalog_client, "variants_brief", variants_brief)
    monkeypatch.setattr(catalog_client, "swap_stock", swap_stock)
    monkeypatch.setattr(catalog_client, "adjust_stock", adjust_stock)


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


async def _product(db, product_id, *, stock=10, price=1000):
    product = Product(id=product_id, tenant_id=TENANT, name=product_id,
                      price_cents=price, currency="USD", stock=stock,
                      active=True)
    db.add(product)
    await db.flush()
    return product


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


async def test_replace_item_sets_original_item_and_audit(db_session,
                                                         catalog_authority):
    await _product(db_session, "old-product", stock=0)
    await _product(db_session, "new-product")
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


async def test_split_order_item_creates_child_and_tracks_allocated(db_session):
    order = await _order(db_session, status="paid")
    item = await _item(db_session, order, product_id="p1")
    child = await split_order_item(
        db_session, tenant_id=TENANT, order_id=order.id,
        order_item_id=item.id, qty=1, reason="partial ship",
        actor_id="op1")

    assert child.order_kind == "split"
    assert child.parent_order_id == order.id
    assert child.total_cents == 1000
    child_item = (await db_session.scalars(select(OrderItem).where(
        OrderItem.order_id == child.id))).one()
    assert child_item.qty == 1
    assert child_item.original_item_id == item.id
    # Parent and child form an exact partition of the original quantity.
    assert item.qty == 1
    assert item.allocated_qty == 1
    assert item.original_qty == 2
    rows = (await db_session.scalars(select(OrderOperation).where(
        OrderOperation.order_id == order.id,
        OrderOperation.operation == "split"))).all()
    assert len(rows) == 1


async def test_split_requires_smaller_positive_qty(db_session):
    order = await _order(db_session, status="paid")
    item = await _item(db_session, order, product_id="p1")
    with pytest.raises(ValueError, match="positive"):
        await split_order_item(db_session, tenant_id=TENANT, order_id=order.id,
                               order_item_id=item.id, qty=0)
    with pytest.raises(ValueError, match="smaller"):
        await split_order_item(db_session, tenant_id=TENANT, order_id=order.id,
                               order_item_id=item.id, qty=2)


async def test_reship_order_item_creates_child_without_mutating_parent(
        db_session, catalog_authority):
    await _product(db_session, "p1")
    order = await _order(db_session, status="delivered")
    item = await _item(db_session, order, product_id="p1")
    child = await reship_order_item(
        db_session, tenant_id=TENANT, order_id=order.id,
        order_item_id=item.id, qty=1, reason="lost parcel", actor_kind="agent")

    assert child.order_kind == "reshipment"
    assert child.parent_order_id == order.id
    assert item.qty == 2
    child_item = (await db_session.scalars(select(OrderItem).where(
        OrderItem.order_id == child.id))).one()
    assert child_item.product_id == "p1"
    assert child_item.qty == 1


async def test_merge_orders_combines_items_and_marks_sources(db_session):
    order_a = await _order(db_session, status="paid")
    order_b = Order(tenant_id=TENANT, user_id="user1", order_no="D0-ORDER-B",
                    status="paid", subtotal_cents=2000, total_cents=2000)
    db_session.add(order_b)
    await db_session.flush()
    await _item(db_session, order_a, product_id="p1")
    await _item(db_session, order_b, product_id="p1")
    await _item(db_session, order_b, product_id="p2")

    main = await merge_orders(db_session, tenant_id=TENANT,
                              order_ids=[order_a.id, order_b.id],
                              reason="same buyer")

    assert main.id == order_a.id
    order_b = await db_session.get(Order, order_b.id)
    assert order_b.order_kind == "merged"
    assert order_b.parent_order_id == order_a.id
    items = (await db_session.scalars(select(OrderItem).where(
        OrderItem.order_id == order_a.id))).all()
    assert len(items) == 2
    p1 = [i for i in items if i.product_id == "p1"][0]
    assert p1.qty == 4          # 同商品同规格累加（2 + 2）
    # Authoritative paid-order totals are conserved; they are not recomputed
    # from mutable line snapshots during an operational merge.
    assert main.subtotal_cents == 3000
    rows = (await db_session.scalars(select(OrderOperation).where(
        OrderOperation.order_id == order_b.id,
        OrderOperation.operation == "merge"))).all()
    assert len(rows) == 1


async def test_merge_rejects_different_buyers(db_session):
    order_a = await _order(db_session, status="paid")
    order_b = Order(tenant_id=TENANT, user_id="other", order_no="D0-ORDER-B",
                    status="paid")
    db_session.add(order_b)
    await db_session.flush()
    with pytest.raises(ValueError, match="different buyers"):
        await merge_orders(db_session, tenant_id=TENANT,
                           order_ids=[order_a.id, order_b.id])
