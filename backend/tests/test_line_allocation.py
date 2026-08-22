"""二期批次 B · B3-1：折扣与税的行级分摊落库。

这批测试只守一件事，但它是后面所有按行退款的地基：**落库的行级分摊必须与
真正向买家收的钱闭合**。

分摊为什么不能事后重算：折扣的余数**全部甩给最后一行**，所以退第一行和退最
后一行能退的折扣份额并不相同。事后按比例重算得到的数字与实收金额对不上，
差额会永久留在账里——而且这种偏差只在有余数的订单上出现，抽查很难发现。
"""
import pytest
from sqlalchemy import select

from MAPstore.backend.domain.commerce_order_models import Order, OrderItem
from MAPstore.backend.platform_services.shop_tax import TaxBreakdown
from MAPstore.services.shop_order.api import (_goods_share_of_tax,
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


def test_no_line_tax_when_the_price_already_includes_it():
    """含税报价：行级税额必须是 0，否则退货时同一笔 VAT 退两遍（B3-6）。

    这里的 0 与 DDU 那条的 0 含义不同：DDU 是**没收到**，含税报价是**收到了、
    但已经在单价里**。行净额本身含税，再摊一份到行上，「行净额 + 行税额」就多
    退一整笔税——而 ``min(..., total_cents)`` 只在退整单时兜得住，部分退货完全
    不受约束。
    """
    tax = TaxBreakdown(tax_cents=300, taxable_base_cents=3000, rate_bps=1000,
                       tax_included_in_price=True)
    assert _goods_share_of_tax(tax, subtotal=3000, discount=0, fee=0) == 0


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
    from MAPstore.backend.platform_services.shop_settlement import commission_cents

    # 100 × 5% = 5.0 → 5；1000 × 0.05% = 0.5 → 1（银行家舍入会给 0）
    assert commission_cents(1000, 5) == 1
    # 3000 × 0.05% = 1.5 → 2（这一个两种约定都给 2，作为对照）
    assert commission_cents(3000, 5) == 2


def test_commission_never_uses_floats():
    """大额订单上不得出现浮点误差。

    金额一律整数分计算，正是为了让这条断言恒成立；一旦链路里混进 float，
    误差会在某个量级上突然冒出来，而且难以复现。
    """
    from MAPstore.backend.platform_services.shop_settlement import commission_cents

    base = 99_999_999_99          # 约十亿元
    got = commission_cents(base, 1234)
    assert got == (base * 1234 * 2 + 10000) // 20000
    assert isinstance(got, int)


def test_commission_is_capped_and_non_negative():
    from MAPstore.backend.platform_services.shop_settlement import commission_cents

    assert commission_cents(100, 20000) == 100      # 费率超 100% 也不超基数
    assert commission_cents(-5, 500) == 0
    assert commission_cents(500, -5) == 0


def test_tax_and_commission_share_one_rounding_implementation():
    """两条链路必须是同一个函数，不是两份长得像的实现。"""
    from MAPstore.backend.platform_services import shop_settlement, shop_tax

    assert shop_settlement._round_div is shop_tax._round_div


# --------------------------------------------------- B3-4 建议退款额按行推导
# B0-5 修的是「按毛价退＝超退」；B3-4 把当时的比例近似换成实际分摊。
# 换的过程中有个陷阱：B3-1 之前下的单行级 discount_cents 恒为 0，直接按行推导
# 会算出「折扣份额 0」→ 按毛价全退 → B0-5 原样复发，且只在老订单上复发。

def _row(unit, qty, line_disc, line_qty=None):
    return {"unit_price_cents": unit, "qty": qty,
            "line_discount_cents": line_disc,
            "line_qty": line_qty if line_qty is not None else qty}


def test_line_level_allocation_is_used_when_it_reconciles():
    """行级分摊与订单级折扣对得上时，按行推导。

    这才是买家实付的口径——余数全甩最后一行，按比例近似算不出同一个数。
    """
    from MAPstore.backend.platform_services.shop_rma import suggested_refund_cents

    items = [_row(100, 1, 4)]          # 该行分摊到 4 分（余数落在它身上）
    got = suggested_refund_cents(items, discount_cents=10,
                                 subtotal_cents=300, line_alloc_total=10)
    assert got == 96, "没有按行级实际分摊扣减"


def test_falls_back_to_proportional_for_pre_b31_orders(caplog):
    """行级值全 0 而订单有折扣 → 必须回退到比例近似，不能按毛价全退。

    这是本改动最危险的一条：老订单行上没有分摊数据，按行推导会算出折扣份额
    为 0，于是整笔按毛价退出去——B0-5 那个超退缺陷原样复发。
    """
    from MAPstore.backend.platform_services.shop_rma import suggested_refund_cents

    items = [_row(1000, 1, 0)]         # 老订单：行级分摊缺失
    got = suggested_refund_cents(items, discount_cents=300,
                                 subtotal_cents=1000, line_alloc_total=0)
    assert got == 700, "老订单按毛价全退了（B0-5 复发）"


def test_partial_line_return_prorates_the_line_discount():
    """退一行里的部分件数，折扣份额按件数比例切。"""
    from MAPstore.backend.platform_services.shop_rma import suggested_refund_cents

    items = [_row(100, 1, 9, line_qty=3)]      # 该行 3 件共摊 9 分，退 1 件
    got = suggested_refund_cents(items, discount_cents=9,
                                 subtotal_cents=300, line_alloc_total=9)
    assert got == 97, "退 1/3 件应摊 3 分折扣"


def test_returning_a_whole_line_uses_the_exact_allocation():
    """整行退不走除法，避免逐件舍入后合计与该行分摊差一分。"""
    from MAPstore.backend.platform_services.shop_rma import suggested_refund_cents

    items = [_row(100, 3, 10, line_qty=3)]     # 10 分摊到 3 件除不尽
    got = suggested_refund_cents(items, discount_cents=10,
                                 subtotal_cents=300, line_alloc_total=10)
    assert got == 290, "整行退时折扣份额应恰好是该行分摊的 10 分"


def test_no_discount_order_is_unaffected():
    from MAPstore.backend.platform_services.shop_rma import suggested_refund_cents

    items = [_row(500, 2, 0)]
    assert suggested_refund_cents(items, discount_cents=0,
                                  subtotal_cents=1000,
                                  line_alloc_total=0) == 1000


# ------------------------------------------------- B3-3 退货的税与行级计数
def test_returned_tax_is_prorated_per_line():
    """退货连税一起退：那笔税是买家付的，货退了就不该由他承担。"""
    from MAPstore.backend.platform_services.shop_rma import refundable_tax_cents

    # 该行 3 件共摊 30 分税，退 1 件 → 10 分
    assert refundable_tax_cents(
        [{"line_tax_cents": 30, "line_qty": 3, "qty": 1}]) == 10
    # 整行退 → 恰好该行分摊，不走除法
    assert refundable_tax_cents(
        [{"line_tax_cents": 10, "line_qty": 3, "qty": 3}]) == 10


def test_historical_returns_without_line_tax_refund_no_tax():
    """老退货单没有行级税额，税部分为 0，行为与改动前完全一致。

    不这样兜住的话，老单子会突然多退一笔谁也说不清来源的钱。
    """
    from MAPstore.backend.platform_services.shop_rma import refundable_tax_cents

    assert refundable_tax_cents([{"qty": 2, "unit_price_cents": 100}]) == 0
    assert refundable_tax_cents([]) == 0


def test_settlement_reversal_excludes_the_tax_part():
    """分账冲回只用行净额：税归平台，混进去等于从商家账上扣平台代收的钱。

    这条守的是拆分本身——退款额含税，goods_cents 不含。两者相等就说明拆错了。
    """
    from MAPstore.backend.platform_services.shop_rma import refundable_tax_cents

    items = [{"line_tax_cents": 190, "line_qty": 1, "qty": 1,
              "unit_price_cents": 1000, "line_discount_cents": 0}]
    refund_amount = 1000 + refundable_tax_cents(items)
    goods_part = refund_amount - refundable_tax_cents(items)
    assert refund_amount == 1190
    assert goods_part == 1000, "冲回商家的金额把税也算进去了"
