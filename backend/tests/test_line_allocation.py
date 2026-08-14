"""二期批次 B · B3-1：折扣与税的行级分摊落库。

这批测试只守一件事，但它是后面所有按行退款的地基：**落库的行级分摊必须与
真正向买家收的钱闭合**。

分摊为什么不能事后重算：折扣的余数**全部甩给最后一行**，所以退第一行和退最
后一行能退的折扣份额并不相同。事后按比例重算得到的数字与实收金额对不上，
差额会永久留在账里——而且这种偏差只在有余数的订单上出现，抽查很难发现。
"""
import pytest
from sqlalchemy import select

from app.domain.models import Order, OrderItem
from app.platform_services.shop_tax import TaxBreakdown
from services.shop_order.api import (_goods_share_of_tax,
                                     _stripe_items_with_discount,
                                     allocate_discount, allocate_tax)

pytestmark = pytest.mark.asyncio


# ------------------------------------------------------------ 折扣分摊
def test_allocation_sums_exactly_to_the_discount():
    """分摊之和必须**恰好**等于订单折扣，一分不多不少。

    差一分就意味着买家实付与订单记录对不上，对账时会一直挂着。
    """
    rows = [("a", 333, 1), ("b", 333, 1), ("c", 334, 1)]
    for discount in range(0, 1001, 7):
        cuts = allocate_discount(rows, discount)
        assert sum(cuts) == discount, f"discount={discount} 分摊后合计不等"


def test_remainder_lands_on_the_last_line_not_spread_evenly():
    """余数甩最后一行是既有约定，落库值必须如实反映它。

    这条不是「设计得好」，而是「事实如此」——收款时就是这么算的。测试把它钉
    死，是为了防止有人把它「优化」成平均分摊，从而与历史订单的实收金额分叉。
    """
    rows = [("a", 100, 1), ("b", 100, 1), ("c", 100, 1)]
    cuts = allocate_discount(rows, 10)
    assert cuts == [3, 3, 4], "余数没有落在最后一行"


def test_allocation_never_exceeds_the_line_total():
    """单行折扣不得超过该行金额，否则单价会变成负数。"""
    rows = [("cheap", 100, 1), ("dear", 10_000, 1)]
    cuts = allocate_discount(rows, 5000)
    assert cuts[0] <= 100
    assert sum(cuts) == 5000


def test_zero_and_empty_inputs_are_safe():
    assert allocate_discount([], 500) == []
    assert allocate_discount([("a", 100, 1)], 0) == [0]
    assert allocate_discount([("a", 0, 1)], 100) == [0]


def test_stripe_items_and_stored_allocation_come_from_one_source():
    """向买家收的钱与落库的分摊必须同源。

    这是本批次的核心不变量：两处各算一次，就会在有余数时分叉，而分叉的差额
    正好是退款时退不出来的那部分。
    """
    rows = [("a", 333, 2), ("b", 500, 1)]
    discount = 111
    cuts = allocate_discount(rows, discount)
    items = _stripe_items_with_discount(rows, discount)
    charged = sum(i["unit_amount"] * i["quantity"] for i in items)
    gross = sum(up * q for _, up, q in rows)
    assert gross - charged == discount == sum(cuts)


# ------------------------------------------------------------ 税分摊
def test_tax_allocation_sums_exactly_to_the_tax():
    rows = [("a", 1000, 1), ("b", 2000, 1), ("c", 3001, 1)]
    discounts = [0, 0, 0]
    for tax in range(0, 501, 13):
        shares = allocate_tax(rows, discounts, tax)
        assert sum(shares) == tax


def test_tax_follows_the_discounted_net_not_the_list_price():
    """税基是折扣后成交价，行级分摊必须用净额，不能用原价。

    用原价摊会让打了折的行分到过多的税，退这一行时退还的税多于实收。
    """
    rows = [("a", 1000, 1), ("b", 1000, 1)]
    shares = allocate_tax(rows, [500, 0], 300)
    assert shares[0] < shares[1], "打折的行分到的税不该多于未打折的行"
    assert sum(shares) == 300


def test_shipping_tax_stays_off_the_lines():
    """运费那部分税留在订单级：运费不退，它的税也不该跟着商品退。

    全额摊到商品行上，每退一单就少收一点税，长期是净流出。
    """
    tax = TaxBreakdown(tax_cents=300, taxable_base_cents=3000, rate_bps=1000)
    # 商品净额 2000、应税运费 1000 → 商品只该分到 2/3 的税
    assert _goods_share_of_tax(tax, subtotal=2000, discount=0, fee=1000) == 200


def test_no_tax_is_allocated_for_ddu_orders():
    """DDU 下平台根本没代收税，行级税额必须是 0——没收到的钱无从退起。"""
    tax = TaxBreakdown(tax_cents=300, taxable_base_cents=3000, incoterm="DDU")
    assert _goods_share_of_tax(tax, subtotal=3000, discount=0, fee=0) == 0


def test_all_tax_goes_to_goods_when_shipping_is_not_taxable():
    tax = TaxBreakdown(tax_cents=200, taxable_base_cents=2000, rate_bps=1000)
    assert _goods_share_of_tax(tax, subtotal=2000, discount=0, fee=500) == 200


# ------------------------------------------------------------ 落库
async def test_order_lines_persist_their_allocation(client, db_session,
                                                    monkeypatch):
    """下单后行级 discount_cents 之和等于订单级折扣。

    B1-3 建了这两列但一直是 0；B3-3 要按行推导退款金额，列是空的就推不出来。
    """
    from test_shop import ADDR, _patch_checkout, _register, _setup_shop

    _patch_checkout(monkeypatch)
    _, product = await _setup_shop(db_session)
    _, h = await _register(client, "alloc@x.com", "alloc")
    r = await client.post("/v1/shop/orders", headers=h,
                          json={"product_id": product.id, "qty": 3,
                                "address": ADDR})
    assert r.status_code == 200, r.text

    order = await db_session.scalar(select(Order).where(
        Order.order_no == r.json()["order_no"]))
    lines = (await db_session.scalars(select(OrderItem).where(
        OrderItem.order_id == order.id))).all()
    assert sum(i.discount_cents for i in lines) == order.discount_cents
    # 行级税额不得超过订单税额（运费那份留在订单级）
    assert sum(i.tax_cents for i in lines) <= (order.tax_cents or 0)


# ------------------------------------------------------------ B3-2 舍入
# 全链路只允许一套舍入约定：半值进位、纯整数。此前抽成用 round()（银行家舍入
# 且走浮点），税费用 _round_div，两套并存的结果是对账永远差那么一两分。

def test_commission_rounds_half_up_not_to_even():
    """正好半分时进位，不看奇偶。

    Python 的 round() 是银行家舍入：round(0.5)=0 而 round(1.5)=2。同样是
    「半分」，结果取决于整数部分的奇偶——说不出道理，也无法向商家解释。
    """
    from app.platform_services.shop_settlement import commission_cents

    # 100 × 5% = 5.0 → 5；1000 × 0.05% = 0.5 → 1（银行家舍入会给 0）
    assert commission_cents(1000, 5) == 1
    # 3000 × 0.05% = 1.5 → 2（这一个两种约定都给 2，作为对照）
    assert commission_cents(3000, 5) == 2


def test_commission_never_uses_floats():
    """大额订单上不得出现浮点误差。

    金额一律整数分计算，正是为了让这条断言恒成立；一旦链路里混进 float，
    误差会在某个量级上突然冒出来，而且难以复现。
    """
    from app.platform_services.shop_settlement import commission_cents

    base = 99_999_999_99          # 约十亿元
    got = commission_cents(base, 1234)
    assert got == (base * 1234 * 2 + 10000) // 20000
    assert isinstance(got, int)


def test_commission_is_capped_and_non_negative():
    from app.platform_services.shop_settlement import commission_cents

    assert commission_cents(100, 20000) == 100      # 费率超 100% 也不超基数
    assert commission_cents(-5, 500) == 0
    assert commission_cents(500, -5) == 0


def test_tax_and_commission_share_one_rounding_implementation():
    """两条链路必须是同一个函数，不是两份长得像的实现。"""
    from app.platform_services import shop_settlement, shop_tax

    assert shop_settlement._round_div is shop_tax._round_div
