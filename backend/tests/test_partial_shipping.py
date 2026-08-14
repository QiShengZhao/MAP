"""二期批次 B · B2-3：按行发货（部分发货）。

这批测试守的是四件**会造成实际损失**的事：

1. 库存只扣本次实发的量。按整单扣的话，第一次部分发货就把剩余的货扣光，
   后面真发时库存不够。
2. 第二个包裹是**新建**运单，不是覆写第一条。覆写是 B2 之前的老毛病——上一个
   包裹的运单号就此消失，买家再也查不到它的轨迹。
3. 超发挡在写库之前。一旦 shipped_qty > qty，行级派生会算出订单已全发，而实
   际还有货没出库，且库存被多扣了一笔。
4. 旧请求形状继续可用。发货是不能停的动作，改成必填对象会当场打断既有集成。
"""
import pytest
from sqlalchemy import func, select

from app.domain.models import (Order, OrderItem, Product, Shipment,
                               ShipmentItem)

from test_erp_reliability import _make_product, _register

pytestmark = pytest.mark.asyncio

ADDR = {"name": "B", "line1": "1", "city": "NY", "country": "US"}


async def _paid_order(db_mod, tid: str, user_id: str, no: str,
                      specs: list[tuple[str, int]]) -> tuple[str, list[str]]:
    """建一笔已付款订单；specs 是 [(product_id, qty), ...]。"""
    async with db_mod.SessionLocal() as s:
        order = Order(tenant_id=tid, user_id=user_id, order_no=no,
                      status="paid", total_cents=1999, address=ADDR)
        s.add(order)
        await s.flush()
        line_ids = []
        for pid, qty in specs:
            line = OrderItem(tenant_id=tid, order_id=order.id, product_id=pid,
                             product_name="测试商品", unit_price_cents=1999,
                             qty=qty)
            s.add(line)
            await s.flush()
            line_ids.append(line.id)
        await s.commit()
        return order.id, line_ids


async def _batch(client, headers, order_id: str) -> str:
    r = await client.post("/v1/erp/fulfillment/batches", headers=headers,
                          json={"order_ids": [order_id], "carrier": "17TRACK"})
    assert r.status_code == 200, r.text
    return r.json()["id"]


async def test_partial_shipment_deducts_only_what_shipped(client):
    """发 3 件里的 1 件：库存扣 1，行上记 1，订单变成 partially_shipped。"""
    from app.infra import db as db_mod
    reg, h = await _register(client, "ps1@x.com", "ps1")
    tid = reg["tenant_id"]
    pid = await _make_product(client, db_mod, tid, stock=10)
    oid, line_ids = await _paid_order(db_mod, tid, reg["user_id"],
                                      "SHOP-PS-001", [(pid, 3)])
    batch_id = await _batch(client, h, oid)

    r = await client.post(f"/v1/erp/fulfillment/batches/{batch_id}/ship",
                          headers=h, json={"tracking": {oid: {
                              "tracking_no": "TRK-P1",
                              "items": [{"order_item_id": line_ids[0],
                                         "qty": 1}]}}})
    assert r.status_code == 200, r.text

    async with db_mod.SessionLocal() as s:
        product = await s.scalar(select(Product).where(Product.id == pid))
        assert product.stock == 9, "库存按整单扣了，而不是只扣实发的 1 件"
        line = await s.get(OrderItem, line_ids[0])
        assert line.shipped_qty == 1
        order = await s.get(Order, oid)
        assert order.status == "partially_shipped", (
            "只发了一部分却标成整单已发货——买家会以为货全在路上")


async def test_second_parcel_creates_a_new_shipment(client):
    """第二次发货新建运单，不覆写第一条。

    覆写会让第一个包裹的运单号消失，买家再也查不到它的轨迹；平台侧也无从
    对账「这批货到底走了几个包裹」。
    """
    from app.infra import db as db_mod
    reg, h = await _register(client, "ps2@x.com", "ps2")
    tid = reg["tenant_id"]
    pid = await _make_product(client, db_mod, tid, stock=10)
    oid, line_ids = await _paid_order(db_mod, tid, reg["user_id"],
                                      "SHOP-PS-002", [(pid, 3)])

    first = await _batch(client, h, oid)
    r = await client.post(f"/v1/erp/fulfillment/batches/{first}/ship",
                          headers=h, json={"tracking": {oid: {
                              "tracking_no": "TRK-A",
                              "items": [{"order_item_id": line_ids[0],
                                         "qty": 1}]}}})
    assert r.status_code == 200, r.text

    second = await _batch(client, h, oid)
    r = await client.post(f"/v1/erp/fulfillment/batches/{second}/ship",
                          headers=h, json={"tracking": {oid: {
                              "tracking_no": "TRK-B",
                              "items": [{"order_item_id": line_ids[0],
                                         "qty": 2}]}}})
    assert r.status_code == 200, r.text

    async with db_mod.SessionLocal() as s:
        ships = (await s.scalars(select(Shipment)
                                 .where(Shipment.order_id == oid)
                                 .order_by(Shipment.shipped_at))).all()
        assert [x.tracking_no for x in ships] == ["TRK-A", "TRK-B"], (
            "第二个包裹覆写了第一条运单，第一个运单号丢了")
        detail = await s.scalar(
            select(func.coalesce(func.sum(ShipmentItem.qty), 0))
            .where(ShipmentItem.order_item_id == line_ids[0]))
        assert int(detail) == 3, "运单明细汇总与实发量对不上"
        line = await s.get(OrderItem, line_ids[0])
        assert line.shipped_qty == 3
        order = await s.get(Order, oid)
        assert order.status == "shipped", "行全发完后订单应收敛为 shipped"
        product = await s.scalar(select(Product).where(Product.id == pid))
        assert product.stock == 7, "两次发货共 3 件，库存应从 10 扣到 7"


async def test_over_shipping_is_refused_before_anything_is_written(client):
    """超发被挡下，且不留下任何痕迹——库存、行级量、运单都不该变。"""
    from app.infra import db as db_mod
    reg, h = await _register(client, "ps3@x.com", "ps3")
    tid = reg["tenant_id"]
    pid = await _make_product(client, db_mod, tid, stock=10)
    oid, line_ids = await _paid_order(db_mod, tid, reg["user_id"],
                                      "SHOP-PS-003", [(pid, 2)])
    batch_id = await _batch(client, h, oid)

    r = await client.post(f"/v1/erp/fulfillment/batches/{batch_id}/ship",
                          headers=h, json={"tracking": {oid: {
                              "items": [{"order_item_id": line_ids[0],
                                         "qty": 5}]}}})
    assert r.status_code == 200, r.text
    assert r.json()["skipped"] == ["SHOP-PS-003"], "超发没有被跳过"

    async with db_mod.SessionLocal() as s:
        product = await s.scalar(select(Product).where(Product.id == pid))
        assert product.stock == 10, "超发被拒却仍扣了库存"
        line = await s.get(OrderItem, line_ids[0])
        assert line.shipped_qty == 0
        assert await s.scalar(select(func.count()).select_from(Shipment)
                              .where(Shipment.order_id == oid)) == 0


async def test_legacy_tracking_shape_still_ships_the_whole_order(client):
    """旧形状 {order_id: "TRK"} 继续可用＝整单发货。

    ERP 前端与既有集成都在发这个形状。改成必填对象会当场打断发货，而发货是
    不能停的动作。
    """
    from app.infra import db as db_mod
    reg, h = await _register(client, "ps4@x.com", "ps4")
    tid = reg["tenant_id"]
    pid = await _make_product(client, db_mod, tid, stock=10)
    oid, line_ids = await _paid_order(db_mod, tid, reg["user_id"],
                                      "SHOP-PS-004", [(pid, 2)])
    batch_id = await _batch(client, h, oid)

    r = await client.post(f"/v1/erp/fulfillment/batches/{batch_id}/ship",
                          headers=h, json={"tracking": {oid: "TRK-LEGACY"}})
    assert r.status_code == 200, r.text

    async with db_mod.SessionLocal() as s:
        order = await s.get(Order, oid)
        assert order.status == "shipped"
        line = await s.get(OrderItem, line_ids[0])
        assert line.shipped_qty == 2
        ship = await s.scalar(select(Shipment).where(
            Shipment.order_id == oid))
        assert ship.tracking_no == "TRK-LEGACY"
        product = await s.scalar(select(Product).where(Product.id == pid))
        assert product.stock == 8


async def test_fully_shipped_order_leaves_the_pending_list(client):
    """全发完的订单不再出现在待发货列表，也就建不了第二个批次。

    这是防重复扣库存的**外层**闸门：全发完还能建批次的话，重复点一次「发货」
    就会把库存扣两遍。内层还有 _shipping_plan 的空计划兜底。
    """
    from app.infra import db as db_mod
    reg, h = await _register(client, "ps5@x.com", "ps5")
    tid = reg["tenant_id"]
    pid = await _make_product(client, db_mod, tid, stock=10)
    oid, _ = await _paid_order(db_mod, tid, reg["user_id"],
                               "SHOP-PS-005", [(pid, 2)])

    first = await _batch(client, h, oid)
    assert (await client.post(
        f"/v1/erp/fulfillment/batches/{first}/ship", headers=h,
        json={"tracking": {oid: "TRK-1"}})).status_code == 200

    r = await client.post("/v1/erp/fulfillment/batches", headers=h,
                          json={"order_ids": [oid], "carrier": "17TRACK"})
    assert r.status_code == 400, "全发完的订单仍可建批次，会被重复扣库存"

    async with db_mod.SessionLocal() as s:
        product = await s.scalar(select(Product).where(Product.id == pid))
        assert product.stock == 8
        assert await s.scalar(select(func.count()).select_from(Shipment)
                              .where(Shipment.order_id == oid)) == 1


async def test_partially_shipped_order_stays_in_the_pending_list(client):
    """只发了一部分的订单必须还能建批次，否则剩下的货永远发不出去。"""
    from app.infra import db as db_mod
    reg, h = await _register(client, "ps6@x.com", "ps6")
    tid = reg["tenant_id"]
    pid = await _make_product(client, db_mod, tid, stock=10)
    oid, line_ids = await _paid_order(db_mod, tid, reg["user_id"],
                                      "SHOP-PS-006", [(pid, 3)])

    first = await _batch(client, h, oid)
    assert (await client.post(
        f"/v1/erp/fulfillment/batches/{first}/ship", headers=h,
        json={"tracking": {oid: {"tracking_no": "TRK-1", "items": [
            {"order_item_id": line_ids[0], "qty": 1}]}}})).status_code == 200

    r = await client.post("/v1/erp/fulfillment/batches", headers=h,
                          json={"order_ids": [oid], "carrier": "17TRACK"})
    assert r.status_code == 200, (
        "部分发货后建不了第二个批次，剩下的两件将永远发不出去")


def test_shipping_plan_rejects_lines_from_another_order():
    """行不属于本单就拒——否则会扣错订单的货、写出跨单的运单明细。"""
    from types import SimpleNamespace
    from services.shop_erp.api import ShipParcelIn, _shipping_plan

    line = SimpleNamespace(id="li-1", qty=2, shipped_qty=0,
                           product_id="p", variant_id="")
    parcel = ShipParcelIn(items=[{"order_item_id": "li-other", "qty": 1}])
    with pytest.raises(ValueError, match="not in this order"):
        _shipping_plan([line], parcel)


def test_shipping_plan_defaults_to_the_unshipped_remainder():
    """省略 items＝发**剩余**未发的量，不是重发整单的量。"""
    from types import SimpleNamespace
    from services.shop_erp.api import ShipParcelIn, _shipping_plan

    line = SimpleNamespace(id="li-1", qty=5, shipped_qty=2,
                           product_id="p", variant_id="")
    plan = _shipping_plan([line], ShipParcelIn())
    assert [(x[0].id, x[1]) for x in plan] == [("li-1", 3)]


def test_shipping_plan_is_empty_when_nothing_is_left():
    from types import SimpleNamespace
    from services.shop_erp.api import ShipParcelIn, _shipping_plan

    line = SimpleNamespace(id="li-1", qty=2, shipped_qty=2,
                           product_id="p", variant_id="")
    assert _shipping_plan([line], ShipParcelIn()) == []


def test_shipping_plan_sums_duplicate_lines_before_checking():
    """同一行拆成两条写在一个包裹里，也要按合计判超发。

    分开判的话「2 件 + 2 件」对一条只剩 3 件的行会各自通过，合起来就超发了。
    """
    from types import SimpleNamespace
    from services.shop_erp.api import ShipParcelIn, _shipping_plan

    line = SimpleNamespace(id="li-1", qty=3, shipped_qty=0,
                           product_id="p", variant_id="")
    parcel = ShipParcelIn(items=[{"order_item_id": "li-1", "qty": 2},
                                 {"order_item_id": "li-1", "qty": 2}])
    with pytest.raises(ValueError, match="only 3 left"):
        _shipping_plan([line], parcel)
