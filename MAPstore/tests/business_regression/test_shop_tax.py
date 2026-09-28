"""跨境税费计算：DDP/DDU、含税倒推、起征点、折扣税基、取整。

金额差一分在跨境结算里就是对账不平，这里逐分校验。
"""
import pytest

from MAPstore.backend.platform_services.shop_tax import DDP, DDU, TaxBreakdown, compute_tax


class Rule:
    """最小税规桩：字段名与 TaxRule 一致。"""

    def __init__(self, **kw):
        self.kind = kw.get("kind", "vat")
        self.rate_bps = kw.get("rate_bps", 0)
        self.duty_rate_bps = kw.get("duty_rate_bps", 0)
        self.de_minimis_cents = kw.get("de_minimis_cents", 0)
        self.de_minimis_waives_tax = kw.get("de_minimis_waives_tax", False)
        self.incoterm = kw.get("incoterm", DDP)
        self.price_includes_tax = kw.get("price_includes_tax", False)
        self.shipping_taxable = kw.get("shipping_taxable", True)
        self.tax_id = kw.get("tax_id", "")


class _Order:
    """最小订单桩：字段名与 Order 一致（只含算退税要用到的那些）。"""

    def __init__(self, **kw):
        self.subtotal_cents = kw.get("subtotal_cents", 10_000)
        self.shipping_fee_cents = kw.get("shipping_fee_cents", 500)
        self.discount_cents = kw.get("discount_cents", 0)
        self.duty_cents = kw.get("duty_cents", 0)
        self.tax_cents = kw.get("tax_cents", 0)
        self.tax_rate_bps = kw.get("tax_rate_bps", 1900)
        self.incoterm = kw.get("incoterm", DDP)
        self.total_cents = kw.get("total_cents", 0)


# ---------- B3-7：这笔退款应冲减多少销项税 ----------
def test_creditable_tax_uses_the_split_when_the_caller_knows_it():
    """价外税且调用方给了拆分（RMA）：退款额减商品净额就是税。"""
    from MAPstore.backend.platform_services.shop_tax import creditable_tax_cents

    o = _Order(tax_cents=1_995, total_cents=12_495)      # 税另加在价上
    assert creditable_tax_cents(o, 5_950, goods_cents=5_000) == 950


def test_creditable_tax_falls_back_to_proration_without_a_split():
    """管理端按金额直接退，没有行信息，只能按订单比例摊。

    整单退时这个比例必然是 1，冲减额应恰好等于代收的全部税额——差一分都说明
    比例算错了。
    """
    from MAPstore.backend.platform_services.shop_tax import creditable_tax_cents

    o = _Order(tax_cents=1_995, total_cents=12_495)
    assert creditable_tax_cents(o, 12_495) == 1_995
    # 退一半：6248 × 1995 / 12495 = 997.58 → 半值进位 998（与 _round_div 同源）
    assert creditable_tax_cents(o, 6_248) == 998


def test_creditable_tax_backs_it_out_of_inclusive_prices():
    """价内税：退款额本身含税，从含税额里倒推 r/(1+r)。

    这一支不能看 goods_cents——含税报价下行级税额是 0（B3-6），拆分给不出税。
    照拆分算会得到 0，EU 订单的销项冲减就永远丢失。
    """
    from MAPstore.backend.platform_services.shop_tax import creditable_tax_cents

    # 10000 + 500 全含 19% VAT：total 里没有额外税额
    o = _Order(tax_cents=1_676, total_cents=10_500)
    assert creditable_tax_cents(o, 10_500) == 1_676
    assert creditable_tax_cents(o, 10_500, goods_cents=10_500) == 1_676


def test_no_creditable_tax_for_ddu():
    """DDU 平台没代收，冲减恒 0——凭空冲一笔没缴过的税比漏冲更麻烦。"""
    from MAPstore.backend.platform_services.shop_tax import creditable_tax_cents

    o = _Order(tax_cents=1_995, total_cents=10_500, incoterm=DDU)
    assert creditable_tax_cents(o, 10_500) == 0
    assert creditable_tax_cents(o, 5_000, goods_cents=4_000) == 0


# ---------- 未配置税规 ----------
def test_no_rule_means_no_tax():
    b = compute_tax(None, 10_000, 500)
    assert b == TaxBreakdown(incoterm=DDU)
    assert b.payable_cents == 0 and b.buyer_pays_on_delivery_cents == 0


# ---------- 不含税报价（美国习惯）：税加在价格之上 ----------
def test_exclusive_tax_is_added_on_top():
    # 20% VAT，商品 100.00 + 运费 10.00，运费计税
    b = compute_tax(Rule(rate_bps=2000), 10_000, 1_000)
    assert b.taxable_base_cents == 11_000
    assert b.tax_cents == 2_200
    assert b.payable_cents == 2_200          # 需追加到应付
    assert b.collected is True


def test_shipping_excluded_from_base_when_not_taxable():
    b = compute_tax(Rule(rate_bps=2000, shipping_taxable=False),
                    10_000, 1_000)
    assert b.taxable_base_cents == 10_000
    assert b.tax_cents == 2_000


# ---------- 含税报价（欧盟 B2C 法定）：税从价格里倒推 ----------
def test_inclusive_tax_is_extracted_not_added():
    # 含 20% VAT 的 120.00 里，税额应为 20.00，且不再追加到应付
    b = compute_tax(Rule(rate_bps=2000, price_includes_tax=True),
                    12_000, 0)
    assert b.tax_cents == 2_000
    assert b.tax_included_in_price is True
    assert b.payable_cents == 0, "含税价再加税就是重复收税"


def test_inclusive_extraction_is_exact_for_common_eu_rates():
    """倒推公式 base×r/(1+r) 在常见税率下必须精确。"""
    for rate, gross, want in [
        (1900, 11_900, 1_900),   # 德国 19%
        (2000, 12_000, 2_000),   # 法国 20%
        (2100, 12_100, 2_100),   # 荷兰/西班牙 21%
        (2500, 12_500, 2_500),   # 瑞典/丹麦 25%
    ]:
        b = compute_tax(Rule(rate_bps=rate, price_includes_tax=True), gross)
        assert b.tax_cents == want, f"{rate}bps 倒推错误"


# ---------- 折扣先抵减再计税 ----------
def test_discount_reduces_taxable_base():
    b = compute_tax(Rule(rate_bps=2000), 10_000, 0, discount_cents=2_000)
    assert b.taxable_base_cents == 8_000
    assert b.tax_cents == 1_600


def test_discount_cannot_push_base_negative():
    b = compute_tax(Rule(rate_bps=2000), 1_000, 0, discount_cents=9_999)
    assert b.taxable_base_cents == 0 and b.tax_cents == 0


# ---------- 关税与起征点 ----------
def test_duty_charged_above_de_minimis():
    # 商品 200.00 超过 150.00 起征点，关税 5%
    b = compute_tax(Rule(rate_bps=0, duty_rate_bps=500,
                         de_minimis_cents=15_000), 20_000)
    assert b.duty_cents == 1_000
    assert b.duty_free_under_de_minimis is False


def test_duty_waived_under_de_minimis():
    b = compute_tax(Rule(rate_bps=2000, duty_rate_bps=500,
                         de_minimis_cents=15_000), 10_000)
    assert b.duty_cents == 0
    assert b.duty_free_under_de_minimis is True
    # 欧盟式：免关税但仍征进口增值税
    assert b.tax_cents == 2_000


def test_de_minimis_can_waive_tax_too():
    """美国式 Section 321：低于起征点连税一并免。"""
    b = compute_tax(Rule(rate_bps=2000, duty_rate_bps=500,
                         de_minimis_cents=80_000,
                         de_minimis_waives_tax=True), 10_000, 1_000)
    assert b.tax_cents == 0 and b.duty_cents == 0
    assert b.payable_cents == 0


def test_de_minimis_boundary_is_inclusive():
    """恰好等于起征点视为免征（海关口径为"不超过"）。"""
    rule = Rule(duty_rate_bps=500, de_minimis_cents=15_000)
    assert compute_tax(rule, 15_000).duty_cents == 0
    assert compute_tax(rule, 15_001).duty_cents > 0


def test_duty_base_excludes_shipping():
    """关税按商品申报价值计，不含运费。"""
    b = compute_tax(Rule(duty_rate_bps=1000), 10_000, 5_000)
    assert b.duty_cents == 1_000


# ---------- DDU：只展示不代收 ----------
def test_ddu_does_not_add_to_payable():
    b = compute_tax(Rule(rate_bps=2000, duty_rate_bps=500, incoterm=DDU),
                    10_000, 1_000)
    assert b.tax_cents == 2_200 and b.duty_cents == 500
    assert b.collected is False
    assert b.payable_cents == 0, "DDU 下不得把税费计入应付"
    assert b.buyer_pays_on_delivery_cents == 2_700


def test_missing_tax_rule_is_zero_amount_ddu_not_fake_prepaid_tax():
    b = compute_tax(None, 10_000, 1_000)
    assert b.incoterm == DDU
    assert b.collected is False
    assert b.payable_cents == 0
    assert b.buyer_pays_on_delivery_cents == 0


def test_ddp_collects_tax_and_duty():
    b = compute_tax(Rule(rate_bps=2000, duty_rate_bps=500, incoterm=DDP),
                    10_000, 1_000)
    assert b.payable_cents == 2_200 + 500
    assert b.buyer_pays_on_delivery_cents == 0


def test_unknown_incoterm_falls_back_to_ddp():
    """脏数据不能导致漏收税费。"""
    b = compute_tax(Rule(rate_bps=2000, incoterm="XXX"), 10_000)
    assert b.incoterm == DDP and b.collected is True


# ---------- 取整 ----------
def test_rounding_is_half_up_to_the_cent():
    # 3.33 × 7.5% = 0.24975 → 0.25
    b = compute_tax(Rule(rate_bps=750), 333)
    assert b.tax_cents == 25
    # 1.00 × 0.5% = 0.005 → 0.01（半分进位）
    assert compute_tax(Rule(rate_bps=50), 100).tax_cents == 1


def test_zero_rate_produces_zero_tax():
    b = compute_tax(Rule(rate_bps=0), 99_999, 9_999)
    assert b.tax_cents == 0 and b.payable_cents == 0


# ---------- 序列化 ----------
def test_as_dict_exposes_derived_fields():
    d = compute_tax(Rule(rate_bps=2000, incoterm=DDU), 10_000).as_dict()
    assert d["collected"] is False
    assert d["payable_cents"] == 0
    assert d["due_on_delivery_cents"] == 2_000
    assert d["rate_bps"] == 2000


@pytest.mark.parametrize("goods,shipping,discount", [
    (0, 0, 0), (1, 0, 0), (10**7, 10**5, 0), (5_000, 500, 5_000),
])
def test_never_negative(goods, shipping, discount):
    b = compute_tax(Rule(rate_bps=2000, duty_rate_bps=500),
                    goods, shipping, discount)
    assert b.tax_cents >= 0 and b.duty_cents >= 0
    assert b.taxable_base_cents >= 0 and b.payable_cents >= 0
