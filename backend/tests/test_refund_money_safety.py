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
from MAPstore.backend.domain import erp_models  # noqa: F401
from app.domain.models import SellerShop
from MAPstore.backend.domain.commerce_order_models import OrderItem, SellerLedgerEntry, TaxRule
from MAPstore.backend.platform_services.shop_settlement import (COMMISSION,
                                                   COMMISSION_REFUND, REFUND,
                                                   SALE)

from test_shop_round6 import (_make_admin, _paid_order, _register,
                              _setup_shop)

pytestmark = pytest.mark.asyncio


async def test_refund_settlement_failure_is_not_swallowed(monkeypatch):
    """A ledger failure must roll back local refund state and remain retryable."""
    from types import SimpleNamespace

    from MAPstore.backend.platform_services import shop_settlement
    from MAPstore.services.shop_order.api import refund_settlement

    async def fail(*args, **kwargs):
        raise RuntimeError("ledger unavailable")

    monkeypatch.setattr(shop_settlement, "accrue_order_refund", fail)
    order = SimpleNamespace(order_no="SHOP-LEDGER-FAIL")
    with pytest.raises(RuntimeError, match="ledger unavailable"):
        await refund_settlement(object(), order, 100, "100")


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
    from MAPstore.backend.platform_services.shop_settlement import accrue_order_paid
    # 卖家是**商品所属租户**，不是下单买家的租户；取错的话 _seller_shop 查不到
    # 店铺，accrue_order_paid 直接 skip，测试就成了空跑。
    order.seller_tenant_id = product.tenant_id
    result = await accrue_order_paid(db_session, order)
    await db_session.commit()
    return result


def _patch_refund(monkeypatch, refund_id="re_x", delay=False):
    from MAPstore.backend.platform_services import stripe_shop

    async def fake_refund(self, pi, reason="requested_by_customer",
                          amount_cents=0, **kwargs):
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


async def test_ambiguous_provider_refund_never_advances_local_money_state(
        client, db_session, monkeypatch):
    """An empty adapter response is not evidence that money was returned."""
    from MAPstore.backend.platform_services import stripe_shop

    _, product = await _setup_shop(db_session)
    _, headers = await _register(client, "b3-empty@x.com", "b3-empty")
    order = await _paid_order(client, db_session, monkeypatch, headers,
                              product, qty=1)
    admin = await _make_admin(client, db_session)

    async def ambiguous_refund(self, pi, reason="requested_by_customer",
                               amount_cents=0, **kwargs):
        return {}

    monkeypatch.setattr(stripe_shop.StripeShopClient, "create_refund",
                        ambiguous_refund)
    response = await client.post(
        f"/v1/platform/orders/{order.id}/refund", headers=admin,
        json={"amount_cents": 1})
    assert response.status_code == 502
    await db_session.refresh(order)
    assert order.status == "paid"
    assert int(order.refunded_cents or 0) == 0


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


# ------------------------------------------- B3-6 含税报价不得重复退税
# 口径见 docs/phase2/decisions/refund-tax.md（B-TAX1）不变量 2。
# 这三条守的是同一件事：**买家拿回的钱不能多于他为这批货付出的钱**。断言一律
# 从「买家实付」出发，不从分摊函数的返回值出发——后者正是要被检验的东西。

async def _order_with_tax(client, db_session, monkeypatch, *, email,
                          inclusive: bool, qty=2):
    """下一单带税的、已发货的订单（已发货才谈得上退货）。"""
    _, product = await _setup_shop(db_session)
    db_session.add(TaxRule(tenant_id=product.tenant_id, country="US",
                           rate_bps=1900, incoterm="DDP", kind="vat",
                           price_includes_tax=inclusive))
    await db_session.commit()
    _, h = await _register(client, email, email.split("@")[0])
    order = await _paid_order(client, db_session, monkeypatch, h, product,
                              qty=qty, status="shipped")
    line = await db_session.scalar(select(OrderItem).where(
        OrderItem.order_id == order.id))
    # 税规没被取到的话，下面所有断言都会在「税额恒 0」上恒真——测试全绿却什么
    # 也没守住。这一句把空跑挡在门外。
    assert order.tax_cents > 0, "税规没生效，本用例成了空跑"
    return order, line, h


async def _rma_refund_cents(client, headers, order, line, qty) -> int:
    """走真链路建退货单，返回它算出的退款额。"""
    r = await client.post(f"/v1/shop/orders/{order.id}/returns",
                          headers=headers,
                          json={"reason": "尺寸不合适",
                                "items": [{"order_item_id": line.id,
                                           "qty": qty}]})
    assert r.status_code == 200, r.text
    return int(r.json()["refund_amount_cents"])


async def test_inclusive_price_return_does_not_refund_the_vat_twice(
        client, db_session, monkeypatch):
    """含税报价退 1 件：退款额 = 单价，一分不多。

    含税报价下单价**本身含 VAT**。若行级还摊着一份税，退款额就成了「含税单价
    + 再来一笔税」——实测多退约 15.97%（19% 税率）。这条是那个缺陷的直译。
    """
    order, line, h = await _order_with_tax(client, db_session, monkeypatch,
                                           email="b36i@x.com", inclusive=True)
    assert line.tax_cents == 0, "含税报价的行级税额必须是 0（税已在单价里）"

    got = await _rma_refund_cents(client, h, order, line, qty=1)
    assert got == line.unit_price_cents, (
        f"退 1 件应恰好退回含税单价 {line.unit_price_cents}，实际 {got}")


async def test_inclusive_price_full_return_excludes_the_shipping_fee(
        client, db_session, monkeypatch):
    """含税报价退整行：退款额 = 商品净额，运费不退。

    这条单列是因为 ``min(..., total_cents)`` 会把「多退税」悄悄换成「多退运费」
    ——退整单时退款额恰好被顶到订单总额，看着合理，实则连运费一起退了。
    cap 不是保护，它只是把一种错换成另一种错。
    """
    order, line, h = await _order_with_tax(client, db_session, monkeypatch,
                                           email="b36f@x.com", inclusive=True)
    assert order.shipping_fee_cents > 0, "运费为 0 的话这条测试什么也没测"

    got = await _rma_refund_cents(client, h, order, line, qty=line.qty)
    assert got == order.subtotal_cents
    assert got == order.total_cents - order.shipping_fee_cents, (
        f"退整行把运费也退了：{got} vs 应为 "
        f"{order.total_cents - order.shipping_fee_cents}")


async def test_exclusive_price_return_still_refunds_the_tax(
        client, db_session, monkeypatch):
    """不含税报价：行为逐分不变——税照退，运费与运费那份税照旧不退。

    B3-6 只该动含税报价这一支。这条钉住另一支没被顺手改坏：买家在货款之外
    另付了税，货退了那笔税就该跟着回去（B-TAX1 不变量 1）。
    """
    order, line, h = await _order_with_tax(client, db_session, monkeypatch,
                                           email="b36e@x.com", inclusive=False)
    assert line.tax_cents > 0, "不含税报价的行级税额不该是 0，否则税退不出去"

    got = await _rma_refund_cents(client, h, order, line, qty=line.qty)
    assert got == line.unit_price_cents * line.qty + line.tax_cents
    assert got < order.total_cents, "运费与运费那份税不该退"


# --------------------------------------------- B3-7 退税必须留下可冲减的记录
# 退给买家的税要能在申报时冲掉，否则平台按原始销项缴、这笔税就是净损失。
# 这一组守的是「钱退了，账上有据」——只测记录本身，不测申报。

async def _refund_all(client, padm, order):
    r = await client.post(f"/v1/platform/orders/{order.id}/refund",
                          headers=padm)
    assert r.status_code == 200, r.text


async def test_refunded_tax_is_recorded_for_exclusive_orders(
        client, db_session, monkeypatch):
    """价外税整单退：应冲减的销项税 = 订单代收的全部税额。"""
    order, _line, _h = await _order_with_tax(client, db_session, monkeypatch,
                                             email="b37e@x.com",
                                             inclusive=False)
    _patch_refund(monkeypatch, "re_t7e")
    await _refund_all(client, await _make_admin(client, db_session), order)

    await db_session.refresh(order)
    assert order.refunded_tax_cents == order.tax_cents > 0, (
        "整单退却没把代收的税记成应冲减，申报时这笔税冲不掉")


async def test_refunded_tax_is_recorded_for_inclusive_orders(
        client, db_session, monkeypatch):
    """价内税整单退：税在价里，也必须记——否则 EU 订单的冲减全部丢失。

    这一支最容易被漏：`refunded_cents` 里看不出税，行级税额又是 0（B3-6），
    不从含税额里倒推就等于认定「EU 退货不产生任何销项冲减」。
    """
    order, _line, _h = await _order_with_tax(client, db_session, monkeypatch,
                                             email="b37i@x.com",
                                             inclusive=True)
    _patch_refund(monkeypatch, "re_t7i")
    await _refund_all(client, await _make_admin(client, db_session), order)

    await db_session.refresh(order)
    assert order.refunded_tax_cents == order.tax_cents > 0, (
        "价内税退款没记冲减额，EU 订单的销项税将永远冲不掉")


async def test_ddu_refund_records_no_creditable_tax(
        client, db_session, monkeypatch):
    """DDU：税由承运商向买家收，平台没代收也没申报，无税可冲。

    这条挡的是反向的错——凭空冲减一笔从没缴过的税，比漏冲更麻烦。
    """
    _, product = await _setup_shop(db_session)
    db_session.add(TaxRule(tenant_id=product.tenant_id, country="US",
                           rate_bps=1900, incoterm="DDU", kind="vat"))
    await db_session.commit()
    _, h = await _register(client, "b37d@x.com", "b37d")
    order = await _paid_order(client, db_session, monkeypatch, h, product,
                              qty=2)
    assert order.tax_cents > 0, "DDU 也该记录预估税额，否则本用例是空跑"
    _patch_refund(monkeypatch, "re_t7d")
    await _refund_all(client, await _make_admin(client, db_session), order)

    await db_session.refresh(order)
    assert order.refunded_tax_cents == 0, "DDU 凭空冲减了一笔没代收的税"


async def test_repeated_partial_refunds_never_over_credit_the_tax(
        client, db_session, monkeypatch):
    """多次部分退：逐笔舍入累加不得超过订单代收的税额。

    与 B3-5 那条「冲回不得超过计提基数」同构——冲减额一旦超过实际缴纳额，
    就是向税务机关多要钱，性质比漏冲严重得多。
    """
    order, _line, _h = await _order_with_tax(client, db_session, monkeypatch,
                                             email="b37m@x.com",
                                             inclusive=False)
    _patch_refund(monkeypatch, "re_t7m")
    padm = await _make_admin(client, db_session)

    slice_cents = max(1, order.total_cents // 7)
    for _ in range(6):
        r = await client.post(f"/v1/platform/orders/{order.id}/refund",
                              headers=padm, json={"amount_cents": slice_cents})
        assert r.status_code == 200, r.text

    await db_session.refresh(order)
    assert 0 < order.refunded_tax_cents <= order.tax_cents, (
        f"冲减额 {order.refunded_tax_cents} 超过了代收税额 {order.tax_cents}")


def test_ledger_flags_refunds_that_left_no_tax_record():
    """台账把「代收了税、退了款、却没有退税记录」的订单单列出来。

    混进汇总的话，「应冲减」被低估却看不出原因——而低估的方向恰恰是平台
    多缴税。存量单（0086 之前）必然落在这一类，不能被静默吞掉。
    """
    from scripts.refund_tax_ledger import missing_tax_record, summarize

    rows = [
        {"country": "DE", "currency": "EUR", "incoterm": "DDP",
         "refunded": 1000, "creditable_tax": 160, "tax_collected": 160,
         "duty_unrefunded": 0},
        {"country": "DE", "currency": "EUR", "incoterm": "DDP",
         "refunded": 500, "creditable_tax": 0, "tax_collected": 80,
         "duty_unrefunded": 20},          # 存量单：退了款没记税
        {"country": "US", "currency": "EUR", "incoterm": "DDU",
         "refunded": 300, "creditable_tax": 0, "tax_collected": 50,
         "duty_unrefunded": 0},           # DDU 本就没有记录，不算异常
    ]
    assert summarize(rows)["DE"] == {"orders": 2, "refunded": 1500,
                                     "tax": 160, "duty": 20,
                                     "currency": "EUR"}
    flagged = missing_tax_record(rows)
    assert len(flagged) == 1 and flagged[0]["refunded"] == 500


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
