"""跨境税费与关税计算。

三个概念决定一笔跨境订单的税怎么算，缺一不可：

1. Incoterm（贸易术语）
   DDP = 卖家在结算时代收税费并申报，买家收货无需再付；
   DDU/DAP = 卖家不代收，承运商在派送时向买家收取。
   DDU 下税费只作为"预计到手成本"展示，绝不能计入订单应付金额。

2. 含税 / 不含税报价
   欧盟 B2C 法定要求标价含税（价格标示指令），美国习惯标价不含税、结算时加。
   含税模式下税额要从价格里"倒推"出来，而不是在价格上"加"。

3. De minimis（起征点）
   低于目的国起征额的小包裹是否免征关税/税费取决于目的国当期法规与
   申报事实；不得把历史阈值当作美国上线默认。生产配置无起征点豁免时
   以 DDU/DAP 展示交付时可能由承运商收取的费用。

金额一律用整数分计算，避免浮点误差；除法统一四舍五入到分。
"""
from dataclasses import dataclass, asdict

# 贸易术语
DDP = "DDP"   # 卖家代收税费（Delivered Duty Paid）
DDU = "DDU"   # 买家收货时付（Delivered Duty Unpaid / DAP）
INCOTERMS = (DDP, DDU)

BPS = 10_000  # 基点分母：2000 bps = 20.00%


def _round_div(numerator: int, denominator: int) -> int:
    """四舍五入的整数除法（金额计算不引入浮点）。"""
    if denominator <= 0:
        return 0
    return (numerator * 2 + denominator) // (denominator * 2)


@dataclass(frozen=True)
class TaxBreakdown:
    """一笔订单的税费明细。

    collected 为 True 时 tax_cents / duty_cents 已计入订单应付（DDP）；
    为 False 时二者仅为展示用预估，买家收货时另付给承运商（DDU）。
    """
    tax_cents: int = 0            # 增值税 / GST / 销售税
    duty_cents: int = 0           # 关税
    taxable_base_cents: int = 0   # 计税基数
    rate_bps: int = 0             # 适用税率（基点）
    duty_rate_bps: int = 0
    incoterm: str = DDP
    kind: str = ""                # vat | gst | sales_tax
    tax_included_in_price: bool = False   # 标价是否已含税
    duty_free_under_de_minimis: bool = False
    tax_id: str = ""              # 卖家税务登记号（IOSS/VAT No.）

    @property
    def collected(self) -> bool:
        """是否在结算时代收（DDP 才计入应付金额）。"""
        return self.incoterm == DDP

    @property
    def payable_cents(self) -> int:
        """需要追加到订单应付金额的部分。

        含税报价下税额已在商品价里，不再追加；DDU 下一律不追加。
        """
        if not self.collected:
            return 0
        tax = 0 if self.tax_included_in_price else self.tax_cents
        return tax + self.duty_cents

    @property
    def buyer_pays_on_delivery_cents(self) -> int:
        """DDU 下买家收货时预计还需支付的金额。"""
        return 0 if self.collected else self.tax_cents + self.duty_cents

    def as_dict(self) -> dict:
        d = asdict(self)
        d["collected"] = self.collected
        d["payable_cents"] = self.payable_cents
        d["due_on_delivery_cents"] = self.buyer_pays_on_delivery_cents
        return d


def is_inclusive_ddp_order(*, incoterm: str, tax_cents: int,
                           subtotal_cents: int, shipping_fee_cents: int,
                           discount_cents: int, duty_cents: int,
                           total_cents: int) -> bool:
    """这笔订单是否「算了税但没向买家多收」，即价内税模式。

    直接读税规配置不可靠——规则可能在下单之后被改过。改从订单快照反推：
    应付金额里没有税额的位置，税就是从商品价里倒推出来的。

    DDU 排除在外：那种模式下税由承运商在派送时向买家收，平台既不代收也不申报。

    （原在 ``scripts/inclusive_tax_exposure_report.py``，B3-7 移到生产模块——
    退款侧也要靠它判价内税，而生产代码不该反向依赖 ``scripts/``。）
    """
    if (incoterm or DDP).upper() != DDP or int(tax_cents or 0) <= 0:
        return False
    without_tax = (int(subtotal_cents or 0) + int(shipping_fee_cents or 0)
                   - int(discount_cents or 0) + int(duty_cents or 0))
    return int(total_cents or 0) == without_tax


def creditable_tax_cents(order, refund_cents: int, *,
                         goods_cents: int | None = None) -> int:
    """这笔退款里**应当冲减的销项税**（B-TAX1 §4 差距 3）。

    退给买家的税不是平台自掏腰包——货退了成交额下降，销项税本就该冲减。但
    冲减要有凭据：这个函数算的就是「这一笔退款让平台少欠税务机关多少」，由
    调用方累加进 ``order.refunded_tax_cents``。不记的话，申报时只能按原始销项
    缴，退出去的税就真成了平台的损失。

    三种模式各有各的算法，不能合并：

    - **DDU**：平台没代收，无税可冲，恒 0。
    - **价内税**：税在单价里，退款额本身含税 → 从退款额里倒推 ``r/(1+r)``。
      这一支不看 ``goods_cents``：含税报价下行级税额本就是 0（B3-6），拆分给
      不出税，只能倒推。
    - **价外税**：调用方知道拆分（RMA 传了 ``goods_cents``）就用拆分，退款额
      减商品净额即税；不知道（管理端按金额直接退）只能按订单比例摊。

    ⚠️ 全部只依赖**订单自身的落库快照**，不查 ``TaxRule``——税规可改，历史订单
    的退税额不能随之漂移。
    """
    refund = max(0, int(refund_cents or 0))
    total = int(getattr(order, "total_cents", 0) or 0)
    tax_total = int(getattr(order, "tax_cents", 0) or 0)
    if refund <= 0 or tax_total <= 0 or total <= 0:
        return 0
    if (getattr(order, "incoterm", DDP) or DDP).upper() != DDP:
        return 0

    if is_inclusive_ddp_order(
            incoterm=getattr(order, "incoterm", DDP), tax_cents=tax_total,
            subtotal_cents=getattr(order, "subtotal_cents", 0),
            shipping_fee_cents=getattr(order, "shipping_fee_cents", 0),
            discount_cents=getattr(order, "discount_cents", 0),
            duty_cents=getattr(order, "duty_cents", 0), total_cents=total):
        rate = max(0, int(getattr(order, "tax_rate_bps", 0) or 0))
        return _round_div(refund * rate, BPS + rate) if rate else 0

    if goods_cents is not None:
        return max(0, refund - max(0, int(goods_cents)))
    return _round_div(refund * tax_total, total)


def compute_tax(rule, goods_cents: int, shipping_cents: int = 0,
                discount_cents: int = 0) -> TaxBreakdown:
    """按目的国税规计算税费。

    rule 为 TaxRule（或任何具备同名属性的对象）；rule 为 None 表示该目的地
    未配置税规，返回 DDU/DAP 全零明细（平台不代收，也绝不把 0 显示成已预付），
    由运营决定是否补配置。

    goods_cents 为商品小计，discount_cents 为优惠券折扣（先抵减再计税，
    与各国增值税实务一致：税基是实际成交价）。
    """
    if rule is None:
        return TaxBreakdown(incoterm=DDU)

    rate = max(0, int(getattr(rule, "rate_bps", 0) or 0))
    duty_rate = max(0, int(getattr(rule, "duty_rate_bps", 0) or 0))
    incoterm = getattr(rule, "incoterm", DDP) or DDP
    if incoterm not in INCOTERMS:
        incoterm = DDP
    inclusive = bool(getattr(rule, "price_includes_tax", False))
    shipping_taxable = bool(getattr(rule, "shipping_taxable", True))
    de_minimis = max(0, int(getattr(rule, "de_minimis_cents", 0) or 0))

    # 折扣先抵减商品价：税基是买家实际支付的成交价
    net_goods = max(0, goods_cents - max(0, discount_cents))

    # 起征点按商品申报价值判定（不含运费，与海关口径一致）
    under_de_minimis = bool(de_minimis and net_goods <= de_minimis)

    base = net_goods + (shipping_cents if shipping_taxable else 0)

    if under_de_minimis:
        # 免征关税；进口增值税是否一并免征由 de_minimis_waives_tax 决定
        duty = 0
        if bool(getattr(rule, "de_minimis_waives_tax", False)):
            return TaxBreakdown(
                taxable_base_cents=base, rate_bps=rate,
                duty_rate_bps=duty_rate, incoterm=incoterm,
                kind=getattr(rule, "kind", "") or "",
                tax_included_in_price=inclusive,
                duty_free_under_de_minimis=True,
                tax_id=getattr(rule, "tax_id", "") or "")
    else:
        duty = _round_div(net_goods * duty_rate, BPS)

    if inclusive:
        # 标价已含税：从含税价里倒推税额 base × r / (1 + r)
        tax = _round_div(base * rate, BPS + rate)
    else:
        tax = _round_div(base * rate, BPS)

    return TaxBreakdown(
        tax_cents=tax, duty_cents=duty, taxable_base_cents=base,
        rate_bps=rate, duty_rate_bps=duty_rate, incoterm=incoterm,
        kind=getattr(rule, "kind", "") or "",
        tax_included_in_price=inclusive,
        duty_free_under_de_minimis=under_de_minimis,
        tax_id=getattr(rule, "tax_id", "") or "")
