"""二期批次 B · B3-5：部分退款的资损封条（端到端）。

前面几批测的是分摊函数本身；这一批走**真链路**——下单、付款、退款、分账冲回
一路跑完，断言的是钱。纯函数正确而链路仍然漏钱是完全可能的：函数拼装的顺序、
传参的口径、幂等键的取法，任何一环错了都不会让单元测试变红。

四条主线（对应计划 §5.2 的 B3-5）：折扣订单部分退、含税订单部分退、多次部分
退累计不超退、并发部分退。
"""
import asyncio

import pytest
from sqlalchemy import func, select

# 显式导入 ERP 模型：下单会同步库存到 ERP，而 erp_* 表只有在某个测试模块把
# erp_models 导进来、其表进入 Base.metadata 之后才会被 create_all 建出来。
# 不写这一行，本文件单独跑时会因 "no such table: erp_warehouses" 全红，
# 跟着全量跑却是绿的——这种「只在单独跑时失败」最难查。
from app.domain import erp_models  # noqa: F401
from app.domain.models import OrderItem, SellerLedgerEntry, SellerShop, TaxRule
from app.platform_services.shop_settlement import (COMMISSION,
                                                   COMMISSION_REFUND, REFUND,
                                                   SALE)

from test_shop_round6 import (_make_admin, _paid_order, _register,
                              _setup_shop)

pytestmark = pytest.mark.asyncio


async def _as_seller_shop(db_session, product, rate_bps=1000):
    """把商品所属租户注册成有抽成的卖家店铺，让分账台账真正动起来。

    平台自营店铺（store_slug == "platform"）不进台账，用它测分账等于什么都
    没测——accrue_order_paid 会直接 skip。
    """
    shop = SellerShop(tenant_id=product.tenant_id, store_slug="b3-seller",
                      store_name="B3 卖家", status="active",
                      commission_rate_bps=rate_bps)
    db_session.add(shop)
    await db_session.commit()
    return shop


async def _ledger(db_session, tenant_id: str) -> dict:
    rows = (await db_session.execute(
        select(SellerLedgerEntry.entry_type,
               func.coalesce(func.sum(SellerLedgerEntry.amount_cents), 0))
        .where(SellerLedgerEntry.tenant_id == tenant_id)
        .group_by(SellerLedgerEntry.entry_type))).all()
    return {t: int(v or 0) for t, v in rows}


async def _accrue(db_session, order, product):
    from app.platform_services.shop_settlement import accrue_order_paid
    # 卖家是**商品所属租户**，不是下单买家的租户；取错的话 _seller_shop 查不到
    # 店铺，accrue_order_paid 直接 skip，测试就成了空跑。
    order.seller_tenant_id = product.tenant_id
    result = await accrue_order_paid(db_session, order)
    await db_session.commit()
    return result


def _patch_refund(monkeypatch, refund_id="re_x", delay=False):
    from app.platform_services import stripe_shop

    async def fake_refund(self, pi, reason="requested_by_customer",
                          amount_cents=0):
        if delay:
            await asyncio.sleep(0)      # 让出调度，制造交错
        return {"id": refund_id}
    monkeypatch.setattr(stripe_shop.StripeShopClient, "create_refund",
                        fake_refund)


# ------------------------------------------------------ 折扣订单部分退
async def test_partial_refund_of_a_discounted_order_never_overpays(
        client, db_session, monkeypatch):
    """退款累计不得超过实付。

    这条从买家实付出发反过来卡死上限：不管中间的分摊怎么算、舍入怎么走，
    退出去的钱总额不能比收进来的多。是整条资金链路最后一道闸。
    """
    _, product = await _setup_shop(db_session)
    _, h = await _register(client, "b3d@x.com", "b3-d")
    order = await _paid_order(client, db_session, monkeypatch, h, product,
                              qty=3)
    _patch_refund(monkeypatch, "re_d")
    padm = await _make_admin(client, db_session)

    paid = order.total_cents
    r = await client.post(f"/v1/platform/orders/{order.id}/refund",
                          headers=padm, json={"amount_cents": paid - 1})
    assert r.status_code == 200, r.text
    # 再退 2 分就超过实付，必须被拒
    r = await client.post(f"/v1/platform/orders/{order.id}/refund",
                          headers=padm, json={"amount_cents": 2})
    assert r.status_code == 400, "累计退款超过实付却放行了"

    await db_session.refresh(order)
    assert order.refunded_cents <= paid


async def test_line_allocation_closes_with_the_order_totals(
        client, db_session, monkeypatch):
    """行级分摊之和必须与订单级金额闭合——这是按行退款的地基。

    地基一旦有偏差，后面每一笔按行退款都会带着同样的偏差，且方向一致（不是
    正负抵消），累积起来就是系统性的多退或少退。
    """
    _, product = await _setup_shop(db_session)
    _, h = await _register(client, "b3c@x.com", "b3-c")
    order = await _paid_order(client, db_session, monkeypatch, h, product,
                              qty=3)

    lines = (await db_session.scalars(select(OrderItem).where(
        OrderItem.order_id == order.id))).all()
    assert sum(i.discount_cents for i in lines) == order.discount_cents
    assert sum(i.tax_cents for i in lines) <= (order.tax_cents or 0)
    gross = sum(i.unit_price_cents * i.qty for i in lines)
    assert gross == order.subtotal_cents, "行级毛额与订单小计对不上"


# ------------------------------------------------------ 含税订单部分退
async def test_inclusive_tax_order_reverses_the_full_goods_base(
        client, db_session, monkeypatch):
    """含税订单整单退：商家销售额必须冲平，不能只冲回不含税的那部分。

    这是 B0-4 那条资损线的回归位：total_cents 含税、结算基数不含，按
    「退款额 / total_cents」的比例冲回会让 19% VAT 的订单只冲回约 84%，
    剩下那截永久变成商家可提现余额。
    """
    _, product = await _setup_shop(db_session)
    db_session.add(TaxRule(tenant_id=product.tenant_id, country="US",
                           rate_bps=1900, incoterm="DDP", kind="vat"))
    await _as_seller_shop(db_session, product)
    _, h = await _register(client, "b3t@x.com", "b3-t")
    order = await _paid_order(client, db_session, monkeypatch, h, product,
                              qty=2)
    accrued = await _accrue(db_session, order, product)
    assert "skipped" not in accrued, f"分账没计提：{accrued}"
    _patch_refund(monkeypatch, "re_t")
    padm = await _make_admin(client, db_session)

    r = await client.post(f"/v1/platform/orders/{order.id}/refund",
                          headers=padm)
    assert r.status_code == 200, r.text

    book = await _ledger(db_session, product.tenant_id)
    # 销售额入账与冲回必须相抵；抽成同理
    assert book.get(SALE, 0) + book.get(REFUND, 0) == 0, (
        f"商品净额没冲平，账上还挂着虚假销售额：{book}")
    assert book.get(COMMISSION, 0) + book.get(COMMISSION_REFUND, 0) == 0, (
        f"抽成没冲平：{book}")


# ------------------------------------------------------ 多次部分退
async def test_repeated_partial_refunds_never_exceed_the_base(
        client, db_session, monkeypatch):
    """多次部分退：逐笔舍入不得累积出超额冲回。

    每笔各自舍入、各自冲回，偏差会同向累积。冲回总额一旦超过原计提基数，
    商家余额就变成负数——那是凭空从商家账上多扣的钱。
    """
    _, product = await _setup_shop(db_session)
    await _as_seller_shop(db_session, product, rate_bps=333)
    _, h = await _register(client, "b3m@x.com", "b3-m")
    order = await _paid_order(client, db_session, monkeypatch, h, product,
                              qty=3)
    accrued = await _accrue(db_session, order, product)
    # 不断言这一句，accrue_order_paid 一旦静默 skip，下面所有台账断言都会因为
    # 「台账全空」而恒真——测试永远绿，却什么也没守住。
    assert "skipped" not in accrued, f"分账没计提，本用例成了空跑：{accrued}"
    _patch_refund(monkeypatch, "re_m")
    padm = await _make_admin(client, db_session)

    slice_cents = max(1, order.total_cents // 7)
    for _ in range(6):
        r = await client.post(f"/v1/platform/orders/{order.id}/refund",
                              headers=padm,
                              json={"amount_cents": slice_cents})
        assert r.status_code == 200, r.text

    book = await _ledger(db_session, product.tenant_id)
    # 冲回额（负号）不得超过入账额
    assert -book.get(REFUND, 0) <= book.get(SALE, 0), (
        f"冲回超过了原计提基数：{book}")
    assert book.get(COMMISSION_REFUND, 0) <= -book.get(COMMISSION, 0), (
        f"抽成返还超过了原计提抽成：{book}")
    await db_session.refresh(order)
    assert order.refunded_cents <= order.total_cents


# ------------------------------------------------------ 并发部分退
async def test_concurrent_partial_refunds_do_not_double_spend(
        client, db_session, monkeypatch):
    """并发两笔部分退：合计不得超过实付。

    并发是这条链路最薄弱的地方——两个请求各自读到同一个 refunded_cents，
    各自认为余额够退，于是退出去的钱超过买家实付。这条测试是那个场景的直译。
    """
    _, product = await _setup_shop(db_session)
    _, h = await _register(client, "b3p@x.com", "b3-p")
    order = await _paid_order(client, db_session, monkeypatch, h, product,
                              qty=2)
    _patch_refund(monkeypatch, "re_p", delay=True)
    padm = await _make_admin(client, db_session)

    half = order.total_cents // 2 + 10          # 两笔相加超过实付
    results = await asyncio.gather(
        client.post(f"/v1/platform/orders/{order.id}/refund", headers=padm,
                    json={"amount_cents": half}),
        client.post(f"/v1/platform/orders/{order.id}/refund", headers=padm,
                    json={"amount_cents": half}),
        return_exceptions=True)
    ok = [r for r in results
          if not isinstance(r, Exception) and r.status_code == 200]
    assert ok, f"两笔都失败了，不是并发保护的预期形态：{results}"

    await db_session.refresh(order)
    assert order.refunded_cents <= order.total_cents, (
        f"并发退款超过实付：refunded={order.refunded_cents} "
        f"total={order.total_cents}")
