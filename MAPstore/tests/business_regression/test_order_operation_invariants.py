"""P0 money/stock invariants for split, merge, replace and reship operations."""
import pytest
from sqlalchemy import select, update

from MAPstore.backend.domain.catalog_models import Product
from MAPstore.backend.domain.commerce_order_models import Order, OrderItem, OrderOperation
from MAPstore.services.shop_order.order_operations import (
    merge_orders, replace_order_item, reship_order_item, split_order_item,
)
from MAPstore.runtime.catalog_client import catalog_client
from MAPstore.services.shop_catalog.snapshots import product_snapshot
from MAPstore.services.shop_catalog.stock_operations import atomic_stock_swap

pytestmark = pytest.mark.asyncio
TENANT = "tenant-order-ops-p0"


@pytest.fixture
def catalog_authority(monkeypatch):
    """Use value snapshots and Catalog-owned SQL, never Order-side catalog ORM."""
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
        class _Unavailable(Exception):
            pass

        try:
            async with db.begin_nested():
                for line in lines:
                    result = await db.execute(update(Product).where(
                        Product.id == line["product_id"],
                        Product.tenant_id == tenant_id,
                        Product.stock >= line["qty"]).values(
                        stock=Product.stock - line["qty"]))
                    if result.rowcount != 1:
                        raise _Unavailable
        except _Unavailable:
            return {"ok": False}
        return {"ok": True}

    monkeypatch.setattr(catalog_client, "products_brief", products_brief)
    monkeypatch.setattr(catalog_client, "variants_brief", variants_brief)
    monkeypatch.setattr(catalog_client, "swap_stock", swap_stock)
    monkeypatch.setattr(catalog_client, "adjust_stock", adjust_stock)


async def _order(db, no, *, status="paid", subtotal=2000, shipping=100,
                 discount=100, tax=200, total=2200):
    row = Order(tenant_id=TENANT, seller_tenant_id=TENANT, user_id="buyer",
                order_no=no, status=status, currency="USD",
                subtotal_cents=subtotal, shipping_fee_cents=shipping,
                discount_cents=discount, tax_cents=tax, total_cents=total)
    db.add(row)
    await db.flush()
    return row


async def _item(db, order, *, product_id="old", qty=2, price=1000,
                discount=100, tax=200):
    row = OrderItem(tenant_id=TENANT, order_id=order.id,
                    product_id=product_id, product_name=product_id,
                    unit_price_cents=price, qty=qty, original_qty=qty,
                    discount_cents=discount, tax_cents=tax)
    db.add(row)
    await db.flush()
    return row


async def _product(db, product_id, *, stock=0, price=1000, active=True):
    row = Product(id=product_id, tenant_id=TENANT, name=product_id,
                  price_cents=price, currency="USD", stock=stock,
                  active=active)
    db.add(row)
    await db.flush()
    return row


async def test_split_partitions_money_and_replays_without_duplicate(db_session,
                                                                    catalog_authority):
    order = await _order(db_session, "P0-SPLIT")
    item = await _item(db_session, order)

    child = await split_order_item(
        db_session, tenant_id=TENANT, order_id=order.id,
        order_item_id=item.id, qty=1, operation_key="split-p0")
    replay = await split_order_item(
        db_session, tenant_id=TENANT, order_id=order.id,
        order_item_id=item.id, qty=1, operation_key="split-p0")

    assert replay.id == child.id
    assert item.qty == 1
    child_item = (await db_session.scalars(select(OrderItem).where(
        OrderItem.order_id == child.id))).one()
    assert item.qty + child_item.qty == 2
    assert order.subtotal_cents + child.subtotal_cents == 2000
    assert order.shipping_fee_cents + child.shipping_fee_cents == 100
    assert order.discount_cents + child.discount_cents == 100
    assert order.tax_cents + child.tax_cents == 200
    assert order.total_cents + child.total_cents == 2200
    assert child.payment_ref == "" and child.payment_provider == ""
    operations = (await db_session.scalars(select(OrderOperation).where(
        OrderOperation.operation == "split"))).all()
    assert len(operations) == 1
    assert operations[0].after_json["operation_key"] == "split-p0"


async def test_merge_rejects_paid_unpaid_mix(db_session, catalog_authority):
    paid = await _order(db_session, "P0-PAID", status="paid")
    unpaid = await _order(db_session, "P0-UNPAID", status="pending_payment")
    await _item(db_session, paid)
    await _item(db_session, unpaid)
    with pytest.raises(ValueError, match="paid and unpaid"):
        await merge_orders(db_session, tenant_id=TENANT,
                           order_ids=[paid.id, unpaid.id])


async def test_merge_zeroes_source_and_conserves_money(db_session,
                                                      catalog_authority):
    main = await _order(db_session, "P0-MAIN", subtotal=1000, shipping=50,
                        discount=10, tax=100, total=1140)
    source = await _order(db_session, "P0-SOURCE", subtotal=2000, shipping=70,
                          discount=20, tax=200, total=2250)
    await _item(db_session, main, product_id="a", qty=1, price=1000,
                discount=10, tax=100)
    await _item(db_session, source, product_id="b", qty=2, price=1000,
                discount=20, tax=200)
    result = await merge_orders(db_session, tenant_id=TENANT,
                                order_ids=[main.id, source.id],
                                operation_key="merge-p0")
    assert result.id == main.id
    assert main.total_cents == 3390
    assert source.status == "merged" and source.order_kind == "merged"
    assert source.total_cents == 0 and source.subtotal_cents == 0
    assert not (await db_session.scalars(select(OrderItem).where(
        OrderItem.order_id == source.id))).all()
    replay = await merge_orders(db_session, tenant_id=TENANT,
                                order_ids=[main.id, source.id],
                                operation_key="merge-p0")
    assert replay.id == main.id


async def test_replace_uses_catalog_snapshot_and_atomic_stock_swap(db_session,
                                                                  catalog_authority):
    await _product(db_session, "old", stock=0)
    await _product(db_session, "new", stock=3)
    order = await _order(db_session, "P0-REPLACE", subtotal=1000,
                         shipping=0, discount=0, tax=0, total=1000)
    item = await _item(db_session, order, product_id="old", qty=1,
                       price=1000, discount=0, tax=0)
    changed = await replace_order_item(
        db_session, tenant_id=TENANT, order_id=order.id,
        order_item_id=item.id, replacement_product_id="new",
        operation_key="replace-p0")
    assert changed.product_id == "new" and changed.product_name == "new"
    old = await db_session.get(Product, "old")
    new = await db_session.get(Product, "new")
    assert old.stock == 1 and new.stock == 2
    replay = await replace_order_item(
        db_session, tenant_id=TENANT, order_id=order.id,
        order_item_id=item.id, replacement_product_id="new",
        operation_key="replace-p0")
    assert replay.id == item.id and old.stock == 1 and new.stock == 2


async def test_replace_insufficient_new_stock_does_not_release_old(
        db_session, catalog_authority):
    # The release side must roll back when the replacement side is unavailable.
    await _product(db_session, "old2", stock=2)
    await _product(db_session, "new2", stock=0)
    order = await _order(db_session, "P0-REPLACE-FAIL", subtotal=1000,
                         shipping=0, discount=0, tax=0, total=1000)
    item = await _item(db_session, order, product_id="old2", qty=1,
                       price=1000, discount=0, tax=0)
    with pytest.raises(ValueError, match="stock unavailable"):
        await replace_order_item(
            db_session, tenant_id=TENANT, order_id=order.id,
            order_item_id=item.id, replacement_product_id="new2",
            operation_key="replace-p0-fail")
    old = await db_session.get(Product, "old2")
    new = await db_session.get(Product, "new2")
    assert old.stock == 2 and new.stock == 0 and item.product_id == "old2"


async def test_reship_is_zero_payable_and_idempotent(db_session,
                                                    catalog_authority):
    await _product(db_session, "reship", stock=4)
    order = await _order(db_session, "P0-RESHIP", status="delivered",
                         subtotal=1000, shipping=0, discount=0, tax=0,
                         total=1000)
    item = await _item(db_session, order, product_id="reship", qty=1,
                       price=1000, discount=0, tax=0)
    child = await reship_order_item(
        db_session, tenant_id=TENANT, order_id=order.id,
        order_item_id=item.id, qty=1, operation_key="reship-p0")
    replay = await reship_order_item(
        db_session, tenant_id=TENANT, order_id=order.id,
        order_item_id=item.id, qty=1, operation_key="reship-p0")
    product = await db_session.get(Product, "reship")
    assert replay.id == child.id and product.stock == 3
    assert child.status == "paid" and child.total_cents == 0
    assert child.payment_ref == "" and child.payment_provider == ""
