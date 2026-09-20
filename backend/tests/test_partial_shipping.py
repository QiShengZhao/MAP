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

from MAPstore.backend.domain.catalog_models import Product
from MAPstore.backend.domain.commerce_order_models import Order, OrderItem, Shipment, ShipmentItem

from test_erp_reliability import _make_product, _register

pytestmark = pytest.mark.asyncio

ADDR = {"name": "B", "line1": "1", "city": "NY", "country": "US"}


async def _drain_catalog_stock_outbox(db_mod) -> None:
    """Deliver committed ERP stock movements before reading Catalog state.

    Shipping writes its inventory intent to the ERP outbox in the same owner
    transaction.  Catalog is updated by the dedicated consumer, so an
    assertion against the Catalog projection must deliberately advance that
    consumer rather than rely on the former in-process cross-service write.
    """
    from thor_platform.db_bindings import ERP
    from MAPstore.services.shop_erp.stock_sync import dispatch_pending_stock_sync

    async with db_mod.session_maker(ERP)() as erp_db:
        while await dispatch_pending_stock_sync(db=erp_db):
            pass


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
    from thor_platform import db as db_mod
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
    await _drain_catalog_stock_outbox(db_mod)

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
    from thor_platform import db as db_mod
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
    await _drain_catalog_stock_outbox(db_mod)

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
    from thor_platform import db as db_mod
    reg, h = await _register(client, "ps3@x.com", "ps3")
    tid = reg["tenant_id"]
    pid = await _make_product(client, db_mod, tid, stock=10)
    oid, line_ids = await _paid_order(db_mod, tid, reg["user_id"],
                                      "SHOP-PS-003", [(pid, 2)])
    batch_id = await _batch(client, h, oid)

    r = await client.post(f"/v1/erp/fulfillment/batches/{batch_id}/ship",
                          headers=h, json={"tracking": {oid: {
                              "tracking_no": "TRK-OVERSHIP",
                              "items": [{"order_item_id": line_ids[0],
                                         "qty": 5}]}}})
    assert r.status_code == 409, r.text
    assert "exceeds remaining quantity" in r.text

    missing_tracking = await client.post(
        f"/v1/erp/fulfillment/batches/{batch_id}/ship", headers=h,
        json={"tracking": {oid: {
            "items": [{"order_item_id": line_ids[0], "qty": 1}]}}})
    assert missing_tracking.status_code == 422
    assert "tracking_no is required" in missing_tracking.text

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
    from thor_platform import db as db_mod
    reg, h = await _register(client, "ps4@x.com", "ps4")
    tid = reg["tenant_id"]
    pid = await _make_product(client, db_mod, tid, stock=10)
    oid, line_ids = await _paid_order(db_mod, tid, reg["user_id"],
                                      "SHOP-PS-004", [(pid, 2)])
    batch_id = await _batch(client, h, oid)

    r = await client.post(f"/v1/erp/fulfillment/batches/{batch_id}/ship",
                          headers=h, json={"tracking": {oid: "TRK-LEGACY"}})
    assert r.status_code == 200, r.text
    await _drain_catalog_stock_outbox(db_mod)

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
    from thor_platform import db as db_mod
    reg, h = await _register(client, "ps5@x.com", "ps5")
    tid = reg["tenant_id"]
    pid = await _make_product(client, db_mod, tid, stock=10)
    oid, _ = await _paid_order(db_mod, tid, reg["user_id"],
                               "SHOP-PS-005", [(pid, 2)])

    first = await _batch(client, h, oid)
    assert (await client.post(
        f"/v1/erp/fulfillment/batches/{first}/ship", headers=h,
        json={"tracking": {oid: "TRK-1"}})).status_code == 200
    await _drain_catalog_stock_outbox(db_mod)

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
    from thor_platform import db as db_mod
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
    from MAPstore.services.shop_erp.api import ShipParcelIn, _shipping_plan

    line = SimpleNamespace(id="li-1", qty=2, shipped_qty=0,
                           product_id="p", variant_id="")
    parcel = ShipParcelIn(items=[{"order_item_id": "li-other", "qty": 1}])
    with pytest.raises(ValueError, match="not in this order"):
        _shipping_plan([line], parcel)


def test_shipping_plan_defaults_to_the_unshipped_remainder():
    """省略 items＝发**剩余**未发的量，不是重发整单的量。"""
    from types import SimpleNamespace
    from MAPstore.services.shop_erp.api import ShipParcelIn, _shipping_plan

    line = SimpleNamespace(id="li-1", qty=5, shipped_qty=2,
                           product_id="p", variant_id="")
    plan = _shipping_plan([line], ShipParcelIn())
    assert [(x[0].id, x[1]) for x in plan] == [("li-1", 3)]


def test_shipping_plan_is_empty_when_nothing_is_left():
    from types import SimpleNamespace
    from MAPstore.services.shop_erp.api import ShipParcelIn, _shipping_plan

    line = SimpleNamespace(id="li-1", qty=2, shipped_qty=2,
                           product_id="p", variant_id="")
    assert _shipping_plan([line], ShipParcelIn()) == []


def test_shipping_plan_sums_duplicate_lines_before_checking():
    """同一行拆成两条写在一个包裹里，也要按合计判超发。

    分开判的话「2 件 + 2 件」对一条只剩 3 件的行会各自通过，合起来就超发了。
    """
    from types import SimpleNamespace
    from MAPstore.services.shop_erp.api import ShipParcelIn, _shipping_plan

    line = SimpleNamespace(id="li-1", qty=3, shipped_qty=0,
                           product_id="p", variant_id="")
    parcel = ShipParcelIn(items=[{"order_item_id": "li-1", "qty": 2},
                                 {"order_item_id": "li-1", "qty": 2}])
    with pytest.raises(ValueError, match="only 3 left"):
        _shipping_plan([line], parcel)


# ------------------------------------------------- B2-4 批次记录拣配意图
# 建批次时就把「拣哪几件」落库，仓库照单拣货，发货调用不必再重述一遍。
# 两处各说一套正是错发的来源：单子上写三件、系统里只发一件。

async def test_batch_lines_drive_shipping_without_restating_them(client):
    """批次登记了行级拣配，发货请求不带 items 也只发那几件。"""
    from thor_platform import db as db_mod
    reg, h = await _register(client, "ps7@x.com", "ps7")
    tid = reg["tenant_id"]
    pid = await _make_product(client, db_mod, tid, stock=10)
    oid, line_ids = await _paid_order(db_mod, tid, reg["user_id"],
                                      "SHOP-PS-007", [(pid, 3)])

    r = await client.post("/v1/erp/fulfillment/batches", headers=h,
                          json={"items": [{"order_id": oid,
                                           "carrier": "17TRACK",
                                           "lines": [{
                                               "order_item_id": line_ids[0],
                                               "qty": 1}]}]})
    assert r.status_code == 200, r.text
    batch_id = r.json()["id"]

    r = await client.post(f"/v1/erp/fulfillment/batches/{batch_id}/ship",
                          headers=h, json={"tracking": {oid: "TRK-B24"}})
    assert r.status_code == 200, r.text
    await _drain_catalog_stock_outbox(db_mod)

    async with db_mod.SessionLocal() as s:
        line = await s.get(OrderItem, line_ids[0])
        assert line.shipped_qty == 1, "没按拣货单发货，把整单都发出去了"
        order = await s.get(Order, oid)
        assert order.status == "partially_shipped"
        product = await s.scalar(select(Product).where(Product.id == pid))
        assert product.stock == 9


async def test_request_body_overrides_the_picking_slip(client):
    """请求体优先于批次登记的意图：实际装箱可能因缺货/拆箱临时变化。"""
    from thor_platform import db as db_mod
    reg, h = await _register(client, "ps8@x.com", "ps8")
    tid = reg["tenant_id"]
    pid = await _make_product(client, db_mod, tid, stock=10)
    oid, line_ids = await _paid_order(db_mod, tid, reg["user_id"],
                                      "SHOP-PS-008", [(pid, 3)])

    r = await client.post("/v1/erp/fulfillment/batches", headers=h,
                          json={"items": [{"order_id": oid,
                                           "carrier": "17TRACK",
                                           "lines": [{
                                               "order_item_id": line_ids[0],
                                               "qty": 3}]}]})
    batch_id = r.json()["id"]

    r = await client.post(f"/v1/erp/fulfillment/batches/{batch_id}/ship",
                          headers=h, json={"tracking": {oid: {
                              "tracking_no": "TRK-B24B",
                              "items": [{"order_item_id": line_ids[0],
                                         "qty": 2}]}}})
    assert r.status_code == 200, r.text

    async with db_mod.SessionLocal() as s:
        line = await s.get(OrderItem, line_ids[0])
        assert line.shipped_qty == 2, "现场只装了 2 件，却按拣货单发了 3 件"


async def test_one_shipment_per_order_even_with_many_picked_lines(client):
    """一个订单在批次里有多条拣配记录，也只出一个包裹。

    逐条循环会给同一订单发出多条运单——买家收到一个包裹却看到三个运单号。
    """
    from thor_platform import db as db_mod
    reg, h = await _register(client, "ps9@x.com", "ps9")
    tid = reg["tenant_id"]
    p1 = await _make_product(client, db_mod, tid, stock=10)
    p2 = await _make_product(client, db_mod, tid, stock=10)
    oid, line_ids = await _paid_order(db_mod, tid, reg["user_id"],
                                      "SHOP-PS-009", [(p1, 2), (p2, 1)])

    r = await client.post("/v1/erp/fulfillment/batches", headers=h,
                          json={"items": [{"order_id": oid,
                                           "carrier": "17TRACK",
                                           "lines": [
                                               {"order_item_id": line_ids[0],
                                                "qty": 2},
                                               {"order_item_id": line_ids[1],
                                                "qty": 1}]}]})
    batch_id = r.json()["id"]
    r = await client.post(f"/v1/erp/fulfillment/batches/{batch_id}/ship",
                          headers=h, json={"tracking": {oid: "TRK-ONE"}})
    assert r.status_code == 200, r.text

    async with db_mod.SessionLocal() as s:
        assert await s.scalar(select(func.count()).select_from(Shipment)
                              .where(Shipment.order_id == oid)) == 1, (
            "同一订单出了多条运单")
        assert await s.scalar(
            select(func.count()).select_from(ShipmentItem)
            .where(ShipmentItem.order_item_id.in_(line_ids))) == 2
        order = await s.get(Order, oid)
        assert order.status == "shipped"


async def test_disjoint_lines_may_live_in_two_batches(client):
    """同一订单的不同行分到两个批次是合法拆单，不该被防重闸拒绝。"""
    from thor_platform import db as db_mod
    reg, h = await _register(client, "ps10@x.com", "ps10")
    tid = reg["tenant_id"]
    p1 = await _make_product(client, db_mod, tid, stock=10)
    p2 = await _make_product(client, db_mod, tid, stock=10)
    oid, line_ids = await _paid_order(db_mod, tid, reg["user_id"],
                                      "SHOP-PS-010", [(p1, 1), (p2, 1)])

    first = await client.post("/v1/erp/fulfillment/batches", headers=h,
                              json={"items": [{"order_id": oid,
                                               "lines": [{
                                                   "order_item_id": line_ids[0],
                                                   "qty": 1}]}]})
    assert first.status_code == 200, first.text
    second = await client.post("/v1/erp/fulfillment/batches", headers=h,
                               json={"items": [{"order_id": oid,
                                                "lines": [{
                                                    "order_item_id": line_ids[1],
                                                    "qty": 1}]}]})
    assert second.status_code == 200, (
        "不重叠的行被防重闸拒绝，ERP 侧就走不通拆单发货")


async def test_overlapping_lines_are_still_refused(client):
    """行重叠仍拒：同一件货被两张拣货单认领，仓库会拣两遍。"""
    from thor_platform import db as db_mod
    reg, h = await _register(client, "ps11@x.com", "ps11")
    tid = reg["tenant_id"]
    pid = await _make_product(client, db_mod, tid, stock=10)
    oid, line_ids = await _paid_order(db_mod, tid, reg["user_id"],
                                      "SHOP-PS-011", [(pid, 3)])

    body = {"items": [{"order_id": oid,
                       "lines": [{"order_item_id": line_ids[0], "qty": 1}]}]}
    assert (await client.post("/v1/erp/fulfillment/batches", headers=h,
                              json=body)).status_code == 200
    r = await client.post("/v1/erp/fulfillment/batches", headers=h, json=body)
    assert r.status_code == 409


def test_whole_order_pick_conflicts_with_any_line():
    """整单拣货已把这单全部的货认领走，再开任何单子都会让仓库拣两遍。"""
    from MAPstore.services.shop_erp.api import _batch_lines_conflict

    assert _batch_lines_conflict({""}, [{"order_item_id": "li-1"}])
    assert _batch_lines_conflict({"li-1"}, [])          # 新请求是整单
    assert _batch_lines_conflict({"li-1"}, [{"order_item_id": ""}])
    assert not _batch_lines_conflict(set(), [{"order_item_id": "li-1"}])
    assert not _batch_lines_conflict({"li-1"}, [{"order_item_id": "li-2"}])
