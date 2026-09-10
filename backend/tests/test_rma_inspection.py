"""二期批次 B · B7：RMA 质检入库。

在这之前 ``receive_return`` 按**申请数量**回补库存：买家申请退 3 件、实际寄回
1 件，库存照样加 3。不是判断写错了，是质检结论根本没有落脚处——``ReturnRequest``
上只有一个整单布尔 ``restock``，全库没有任何地方能记「实际收到几件、能不能
再卖」。

这一批把那个落脚处建出来，并让两个下游依赖它：**回补多少库存**、**退多少钱**。
"""
import pytest
from sqlalchemy import select

from MAPstore.backend.domain import erp_models  # noqa: F401  （下单会同步 ERP 库存）
from MAPstore.backend.domain.catalog_models import Product
from MAPstore.backend.domain.commerce_order_models import OrderItem, ReturnRequest, ReturnRequestItem
from MAPstore.backend.platform_services import shop_rma as rma

from test_shop_round6 import _make_admin, _paid_order, _register, _setup_shop

pytestmark = pytest.mark.asyncio


# ------------------------------------------------------------ 纯函数：处置口径
def test_only_resellable_units_go_back_to_stock():
    """报废与翻新件不回补可售库存——把卖不出去的货算成可卖就是超卖的来源。"""
    class R:
        def __init__(self, qty, disp):
            self.received_qty, self.disposition = qty, disp

    rows = [R(2, rma.RESELL), R(3, rma.SCRAP), R(1, rma.REFURBISH), R(4, "")]
    assert rma.resellable_units(rows) == 2


def test_inspection_rejects_receiving_more_than_requested():
    """实收可以少于申请（少寄、丢件），但多于申请必须拒。

    多出来的货不在这张退货单的授权范围内：收下来会让退款额与实物脱钩，
    库存也凭空多一件。
    """
    with pytest.raises(ValueError, match="exceeds requested"):
        rma.validate_inspection(4, 3, rma.NEW, rma.RESELL)
    rma.validate_inspection(1, 3, rma.NEW, rma.RESELL)      # 少收合法


def test_inspection_requires_a_disposition_once_units_arrive():
    """收了货却不说怎么处置，库存无从回补，单据会卡在「收到但没入账」。"""
    with pytest.raises(ValueError, match="disposition"):
        rma.validate_inspection(2, 3, rma.OPENED, "")
    rma.validate_inspection(0, 3, "", "")       # 一件没收到，无需处置


def test_unknown_condition_or_disposition_is_rejected():
    """枚举外的值必须报错。

    这一批反复踩的模式：加个自由文本字段，散落的判据不会报错、只会静默做错
    事——``disposition="resel"``（少个 l）会让这批货永远不回补库存，而没有
    任何地方会喊一声。
    """
    with pytest.raises(ValueError, match="disposition"):
        rma.validate_inspection(1, 3, rma.NEW, "resel")
    with pytest.raises(ValueError, match="condition"):
        rma.validate_inspection(1, 3, "mint", rma.RESELL)


# ------------------------------------------------------------ 端到端：收货
async def _rma_ready(client, db_session, monkeypatch, email, qty=3):
    """建一张已寄回、等待收货的退货单。"""
    _, product = await _setup_shop(db_session)
    _, h = await _register(client, email, email.split("@")[0])
    order = await _paid_order(client, db_session, monkeypatch, h, product,
                              qty=qty, status="shipped")
    line = await db_session.scalar(select(OrderItem).where(
        OrderItem.order_id == order.id))
    r = await client.post(f"/v1/shop/orders/{order.id}/returns", headers=h,
                          json={"reason": "尺寸不合适",
                                "items": [{"order_item_id": line.id,
                                           "qty": qty}]})
    assert r.status_code == 200, r.text
    rid = r.json()["id"]
    padm = await _make_admin(client, db_session)
    # 批准是管理端职权，回寄运单号是买家自己填的（BUYER_TRANSITIONS）——
    # 两个端点分属不同前缀，混在一起会 404 得莫名其妙。
    resp = await client.post(f"/v1/platform/returns/{rid}/approve",
                             headers=padm,
                             json={"return_address": {
                                 "country": "US", "city": "Newark",
                                 "line1": "1 Return Way", "zip": "07102"}})
    assert resp.status_code == 200, resp.text
    resp = await client.post(f"/v1/shop/returns/{rid}/ship", headers=h,
                             json={"carrier": "SF", "tracking_no": "SF123"})
    assert resp.status_code == 200, resp.text
    return rid, line, product, padm, order


async def test_receiving_fewer_units_restocks_only_what_arrived(
        client, db_session, monkeypatch):
    """实收少于申请：只回补实收的那部分。

    这是整条链路的核心断言。旧行为按申请量回补——买家少寄两件，库存就凭空
    多两件，之后照样卖得出去，直到有人盘点才发现对不上。
    """
    rid, line, product, padm, _ = await _rma_ready(
        client, db_session, monkeypatch, "rma1@x.com", qty=3)
    await db_session.refresh(product)   # 下单扣过库存，基线必须重读
    before = product.stock

    resp = await client.post(
        f"/v1/platform/returns/{rid}/receive", headers=padm,
        json={"items": [{"order_item_id": line.id, "received_qty": 1,
                         "condition": rma.NEW, "disposition": rma.RESELL}]})
    assert resp.status_code == 200, resp.text
    assert resp.json()["restocked_units"] == 1
    from sqlalchemy import select
    from MAPstore.backend.domain.order_models import OrderErpStockOutbox
    outbox = await db_session.scalar(select(OrderErpStockOutbox).where(
        OrderErpStockOutbox.operation_key == f"return:{rid}:restock"))
    assert outbox is not None
    assert outbox.tenant_id == product.tenant_id
    assert outbox.qty == 1 and outbox.mtype == "restock"

    await db_session.refresh(product)
    assert product.stock == before + 1, "按申请量回补了，实收只有 1 件"


async def test_scrapped_units_never_return_to_sellable_stock(
        client, db_session, monkeypatch):
    """部分转售、部分报废：只有转售的那部分进可售库存。"""
    rid, line, product, padm, _ = await _rma_ready(
        client, db_session, monkeypatch, "rma2@x.com", qty=3)
    await db_session.refresh(product)   # 下单扣过库存，基线必须重读
    before = product.stock

    resp = await client.post(
        f"/v1/platform/returns/{rid}/receive", headers=padm,
        json={"items": [{"order_item_id": line.id, "received_qty": 3,
                         "condition": rma.DAMAGED, "disposition": rma.SCRAP}]})
    assert resp.status_code == 200, resp.text
    assert resp.json()["restocked_units"] == 0

    await db_session.refresh(product)
    assert product.stock == before, "报废件被加回了可售库存"


async def test_restock_never_touches_reserved_stock(client, db_session,
                                                    monkeypatch):
    """退货回补只加 stock，**不动 reserved_stock**。

    计划 §9.2 的 B7-3 写着「补 reserved_stock 处理」，那条是错的：退货的货
    已经出过库，当初下单占的预留在发货时由 ``fulfill_out`` 释放过了
    （stock_ops.py:117-149）。这里再减一次会把预留扣成负数，让后续下单的
    可售量算多——照计划改反而开一个资损口。

    这条测试钉住的是「不要照着计划改回去」，比勘误文字更硬。
    """
    rid, line, product, padm, _ = await _rma_ready(
        client, db_session, monkeypatch, "rma3@x.com", qty=2)
    await db_session.refresh(product)
    reserved_before = product.reserved_stock

    resp = await client.post(
        f"/v1/platform/returns/{rid}/receive", headers=padm,
        json={"items": [{"order_item_id": line.id, "received_qty": 2,
                         "condition": rma.NEW, "disposition": rma.RESELL}]})
    assert resp.status_code == 200, resp.text

    await db_session.refresh(product)
    assert product.reserved_stock == reserved_before, "退货回补动了预留库存"


async def test_receive_without_inspection_keeps_the_old_behaviour(
        client, db_session, monkeypatch):
    """不传质检数据：按申请量回补，与接质检流程之前逐件一致。

    仓库不会在部署当天就接上质检。旧口径必须原样可用，否则这批改动会让还没
    改流程的仓库当天起全部收货都不回补库存。
    """
    rid, _line, product, padm, _ = await _rma_ready(
        client, db_session, monkeypatch, "rma4@x.com", qty=2)
    await db_session.refresh(product)   # 下单扣过库存，基线必须重读
    before = product.stock

    resp = await client.post(f"/v1/platform/returns/{rid}/receive",
                             headers=padm)
    assert resp.status_code == 200, resp.text
    assert resp.json()["restocked_units"] == 2

    await db_session.refresh(product)
    assert product.stock == before + 2


async def test_over_receiving_is_rejected(client, db_session, monkeypatch):
    rid, line, _product, padm, _ = await _rma_ready(
        client, db_session, monkeypatch, "rma5@x.com", qty=2)
    resp = await client.post(
        f"/v1/platform/returns/{rid}/receive", headers=padm,
        json={"items": [{"order_item_id": line.id, "received_qty": 5,
                         "condition": rma.NEW, "disposition": rma.RESELL}]})
    assert resp.status_code == 400, "收了比申请更多的货却放行"


# ------------------------------------------------------------ 退款按实收封顶
def _patch_refund(monkeypatch, refund_id):
    from MAPstore.backend.platform_services import stripe_shop

    async def fake_refund(self, pi, reason="requested_by_customer",
                          amount_cents=0, **kwargs):
        return {"id": refund_id, "status": "succeeded",
                "amount": amount_cents, "currency": "USD",
                "payment_intent": pi}
    monkeypatch.setattr(stripe_shop.StripeShopClient, "create_refund",
                        fake_refund)


async def test_refund_is_capped_by_what_actually_arrived(
        client, db_session, monkeypatch):
    """退款发生在收货之后，此刻已知实收几件——就不该再按申请量退。

    质检结论如果不影响退款额，质检就是白做的：买家申请退 3 件、只寄回 1 件，
    仍按 3 件退款，平台赔的是另外两件的货款。
    """
    rid, line, _product, padm, order = await _rma_ready(
        client, db_session, monkeypatch, "rma6@x.com", qty=3)
    _patch_refund(monkeypatch, "re_rma")
    rr = await db_session.get(ReturnRequest, rid)
    full = rr.refund_amount_cents
    assert full > 0

    resp = await client.post(
        f"/v1/platform/returns/{rid}/receive", headers=padm,
        json={"items": [{"order_item_id": line.id, "received_qty": 1,
                         "condition": rma.NEW, "disposition": rma.RESELL}]})
    assert resp.status_code == 200, resp.text

    resp = await client.post(f"/v1/platform/returns/{rid}/refund",
                             headers=padm)
    assert resp.status_code == 200, resp.text

    await db_session.refresh(order)
    refunded = order.refunded_cents
    assert refunded < full, (
        f"只收到 1/3 件却按整单退了：{refunded} vs 申请额 {full}")
    assert refunded == round(full / 3), "退款额不是按实收比例"


async def test_refund_without_inspection_data_is_unchanged(
        client, db_session, monkeypatch):
    """没有质检数据的单据按原额退——「没质检」和「质检了但一件没收到」不同。

    用 received_qty 全为 0 判断会把两者混成一个，旧单据的退款会全部变成 0。
    """
    rid, _line, _product, padm, order = await _rma_ready(
        client, db_session, monkeypatch, "rma7@x.com", qty=2)
    _patch_refund(monkeypatch, "re_rma2")
    rr = await db_session.get(ReturnRequest, rid)
    full = rr.refund_amount_cents

    # 收货但不录质检
    assert (await client.post(f"/v1/platform/returns/{rid}/receive",
                              headers=padm)).status_code == 200
    # 抹掉「质检发生过」的痕迹，模拟老单据
    for row in await db_session.scalars(select(ReturnRequestItem).where(
            ReturnRequestItem.return_request_id == rid)):
        row.disposition = ""
    await db_session.commit()

    assert (await client.post(f"/v1/platform/returns/{rid}/refund",
                              headers=padm)).status_code == 200
    await db_session.refresh(order)
    refunded = order.refunded_cents
    assert refunded == full, "老单据的退款额被改了"


# ------------------------------------------------------------ 子表与快照并存
async def test_json_snapshot_is_kept_alongside_the_line_rows(
        client, db_session, monkeypatch):
    """``ReturnRequest.items`` 快照保留不删。

    它回答「买家申请退什么」，子表回答「实际收到什么」。合并会让申请依据被
    后续质检覆写——争议时就说不清当初批的是什么。
    """
    rid, line, _product, padm, _ = await _rma_ready(
        client, db_session, monkeypatch, "rma8@x.com", qty=3)
    await client.post(
        f"/v1/platform/returns/{rid}/receive", headers=padm,
        json={"items": [{"order_item_id": line.id, "received_qty": 1,
                         "condition": rma.DAMAGED, "disposition": rma.SCRAP}]})

    rr = await db_session.get(ReturnRequest, rid)
    await db_session.refresh(rr)
    assert rr.items and rr.items[0]["qty"] == 3, "申请快照被质检结论覆写了"
    rows = list(await db_session.scalars(select(ReturnRequestItem).where(
        ReturnRequestItem.return_request_id == rid)))
    assert len(rows) == 1
    assert rows[0].received_qty == 1 and rows[0].disposition == rma.SCRAP
