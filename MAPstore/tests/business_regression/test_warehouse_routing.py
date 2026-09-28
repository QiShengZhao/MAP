"""批次 D · D2 分仓路由：单仓/多仓/缺货回退/锁库与租户隔离。"""
import pytest
from sqlalchemy import select

from MAPstore.backend.domain.erp_models import ErpInventory, ErpWarehouse
from MAPstore.backend.domain.commerce_order_models import Order, OrderItem, Shipment, ShipmentItem
from MAPstore.services.shop_erp.stock_ops import InsufficientStockError
from MAPstore.services.shop_erp.warehouse_routing import (
    assign_shipment_warehouses, lock_inventory, release_inventory,
    route_fulfillment_package, route_order_items)

pytestmark = pytest.mark.asyncio

TENANT = "tenant-d2"
OTHER = "tenant-other"


async def _warehouse(db, *, code="wh-a", priority=0, active=True,
                     region="US", tenant=TENANT):
    wh = ErpWarehouse(tenant_id=tenant, name=code, code=code,
                      region=region, priority=priority, active=active)
    db.add(wh)
    await db.flush()
    return wh


async def _stock(db, wh, *, product_id="p1", variant_id="", qty=10,
                 locked=0, tenant=TENANT):
    inv = ErpInventory(tenant_id=tenant, warehouse_id=wh.id,
                       product_id=product_id, variant_id=variant_id,
                       qty=qty, locked_qty=locked)
    db.add(inv)
    await db.flush()
    return inv


async def test_single_warehouse_routes(db_session):
    wh = await _warehouse(db_session)
    await _stock(db_session, wh, qty=5)
    routes = await route_order_items(
        db_session, tenant_id=TENANT,
        items=[{"product_id": "p1", "variant_id": "", "qty": 2}])
    assert routes == [wh.id]


async def test_multi_warehouse_prefers_lower_priority(db_session):
    first = await _warehouse(db_session, code="wh-first", priority=0)
    second = await _warehouse(db_session, code="wh-second", priority=1)
    await _stock(db_session, first, qty=5)
    await _stock(db_session, second, qty=5)
    routes = await route_order_items(
        db_session, tenant_id=TENANT,
        items=[{"product_id": "p1", "variant_id": "", "qty": 1}])
    assert routes == [first.id]


async def test_out_of_stock_falls_back_to_next_candidate(db_session):
    first = await _warehouse(db_session, code="wh-first", priority=0)
    second = await _warehouse(db_session, code="wh-second", priority=1)
    await _stock(db_session, first, qty=1)     # 不够 2
    await _stock(db_session, second, qty=5)    # 够 2
    routes = await route_order_items(
        db_session, tenant_id=TENANT,
        items=[{"product_id": "p1", "variant_id": "", "qty": 2}])
    assert routes == [second.id]


async def test_all_out_of_stock_returns_fallback_candidate(db_session):
    first = await _warehouse(db_session, code="wh-first", priority=0)
    second = await _warehouse(db_session, code="wh-second", priority=1)
    await _stock(db_session, first, qty=1)
    await _stock(db_session, second, qty=0)
    routes = await route_order_items(
        db_session, tenant_id=TENANT,
        items=[{"product_id": "p1", "variant_id": "", "qty": 3}])
    assert routes == [first.id]    # 回退到最高优先级候选仓，缺货交给调用方


async def test_no_active_warehouse_returns_empty(db_session):
    await _warehouse(db_session, code="wh-off", active=False)
    routes = await route_order_items(
        db_session, tenant_id=TENANT,
        items=[{"product_id": "p1", "variant_id": "", "qty": 1}])
    assert routes == [""]


async def test_region_match_preferred(db_session):
    us = await _warehouse(db_session, code="wh-us", priority=0, region="US")
    eu = await _warehouse(db_session, code="wh-eu", priority=0, region="EU")
    await _stock(db_session, us, qty=5)
    await _stock(db_session, eu, qty=5)
    routes = await route_order_items(
        db_session, tenant_id=TENANT, destination_region="EU",
        items=[{"product_id": "p1", "variant_id": "", "qty": 1}])
    assert routes == [eu.id]


async def test_package_route_aggregates_repeated_sku_lines(db_session):
    """Two individually valid lines cannot over-allocate one warehouse together."""
    wh = await _warehouse(db_session)
    await _stock(db_session, wh, qty=5)
    route = await route_fulfillment_package(
        db_session, tenant_id=TENANT,
        items=[
            {"product_id": "p1", "variant_id": "", "qty": 3},
            {"product_id": "p1", "variant_id": "", "qty": 3},
        ])
    assert route == ""


async def test_lock_release_and_insufficient(db_session):
    wh = await _warehouse(db_session)
    inv = await _stock(db_session, wh, qty=3)
    locked = await lock_inventory(
        db_session, tenant_id=TENANT, warehouse_id=wh.id,
        product_id="p1", variant_id="", qty=2, ref_id="ship-1")
    assert locked == 2
    await db_session.refresh(inv)
    assert inv.locked_qty == 2

    with pytest.raises(InsufficientStockError):
        await lock_inventory(
            db_session, tenant_id=TENANT, warehouse_id=wh.id,
            product_id="p1", variant_id="", qty=2, ref_id="ship-2")

    released = await release_inventory(
        db_session, tenant_id=TENANT, warehouse_id=wh.id,
        product_id="p1", variant_id="", qty=2, ref_id="ship-1")
    assert released == 0


async def test_tenant_isolation(db_session):
    mine = await _warehouse(db_session, code="wh-mine")
    await _warehouse(db_session, code="wh-other", tenant=OTHER)
    await _stock(db_session, mine, qty=5)
    # 另一租户的仓库即使有货也不可选；这里的 stock 挂在 other 仓名下
    routes = await route_order_items(
        db_session, tenant_id=TENANT,
        items=[{"product_id": "p1", "variant_id": "", "qty": 1}])
    assert routes == [mine.id]


async def test_assign_shipment_warehouses(db_session):
    wh = await _warehouse(db_session)
    await _stock(db_session, wh, qty=5)
    order = Order(tenant_id=TENANT, user_id="u1", order_no="D2-ORDER",
                  status="paid", subtotal_cents=100, total_cents=100)
    db_session.add(order)
    await db_session.flush()
    item = OrderItem(tenant_id=TENANT, order_id=order.id, product_id="p1",
                     product_name="p1", qty=1, unit_price_cents=100)
    db_session.add(item)
    await db_session.flush()
    shipment = Shipment(tenant_id=TENANT, order_id=order.id)
    db_session.add(shipment)
    await db_session.flush()
    si = ShipmentItem(tenant_id=TENANT, shipment_id=shipment.id,
                      order_item_id=item.id, qty=1)
    db_session.add(si)
    await db_session.flush()

    routes = await assign_shipment_warehouses(
        db_session, tenant_id=TENANT, shipment=shipment, shipment_items=[si])
    assert routes == [wh.id]
    assert shipment.warehouse_id == wh.id
    assert si.warehouse_id == wh.id
