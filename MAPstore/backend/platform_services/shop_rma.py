"""退货单（RMA）状态机与退货明细校验。

把"退款"与"退货"接起来：批准退款不等于收到货，只有仓库确认收货
（received）才回补库存，否则会出现钱退了、货没回来、库存却先加回去的坑。

状态单向推进，不允许回退：
    requested → approved → shipped → received → refunded
    requested → rejected            （终态）
    requested/approved → cancelled  （买家寄出前撤销，终态）
"""

REQUESTED = "requested"
APPROVED = "approved"
SHIPPED = "shipped"
RECEIVED = "received"
REFUNDED = "refunded"
REJECTED = "rejected"
CANCELLED = "cancelled"

TERMINAL = frozenset({REFUNDED, REJECTED, CANCELLED})

# 允许的状态迁移；键为当前态，值为可到达的下一态集合
TRANSITIONS: dict[str, frozenset] = {
    REQUESTED: frozenset({APPROVED, REJECTED, CANCELLED}),
    APPROVED: frozenset({SHIPPED, CANCELLED}),
    SHIPPED: frozenset({RECEIVED}),
    RECEIVED: frozenset({REFUNDED}),
    REFUNDED: frozenset(),
    REJECTED: frozenset(),
    CANCELLED: frozenset(),
}

# 买家可自行触发的迁移（其余属管理端职权）
BUYER_TRANSITIONS = frozenset({
    (REQUESTED, CANCELLED),
    (APPROVED, CANCELLED),
    (APPROVED, SHIPPED),      # 填回寄运单号
})


# ---------- 质检（B7-2）----------
# 品相与处置是两件事：品相描述货物**是什么样**，处置决定**怎么办**。合并成
# 一个字段（比如只留 "damaged"）会逼着调用方从品相推断处置，而「拆封过但
# 完好」到底能不能转售是业务决策，不是品相的必然推论。
NEW, OPENED, DAMAGED = "new", "opened", "damaged"
CONDITIONS = frozenset({NEW, OPENED, DAMAGED})

RESELL, SCRAP, REFURBISH = "resell", "scrap", "refurbish"
DISPOSITIONS = frozenset({RESELL, SCRAP, REFURBISH})


def resellable_units(rows) -> int:
    """这批质检结论里可回补可售库存的件数。

    **只有 ``resell`` 计入**。报废件加回库存等于把卖不出去的货算成可卖，超卖
    正是这么来的；翻新件要走翻新流程后再单独入库，此刻也不可售。
    """
    return sum(max(0, int(getattr(r, "received_qty", 0) or 0))
               for r in rows
               if (getattr(r, "disposition", "") or "") == RESELL)


def validate_inspection(received_qty: int, requested_qty: int,
                        condition: str, disposition: str) -> None:
    """校验一行质检录入；不合法抛 ValueError（调用方转 400）。

    实收允许**少于**申请（少寄、丢件），但不允许多于——多出来的货不在这张
    退货单的授权范围内，收下来会让退款额与实物脱钩，库存也凭空多一件。
    """
    if received_qty < 0:
        raise ValueError("received qty must not be negative")
    if received_qty > requested_qty:
        raise ValueError(
            f"received {received_qty} exceeds requested {requested_qty}")
    if condition and condition not in CONDITIONS:
        raise ValueError(f"unknown condition: {condition}")
    if disposition and disposition not in DISPOSITIONS:
        raise ValueError(f"unknown disposition: {disposition}")
    if received_qty > 0 and not disposition:
        # 收了货却不说怎么处置，库存就无从回补，单据会卡在「收到但没入账」
        raise ValueError("disposition is required once units are received")


class InvalidReturnTransition(Exception):
    """非法状态迁移；调用方转成 409。"""

    def __init__(self, current: str, target: str):
        self.current, self.target = current, target
        super().__init__(f"cannot move return from '{current}' to '{target}'")


def can_transition(current: str, target: str) -> bool:
    return target in TRANSITIONS.get(current, frozenset())


def ensure_transition(current: str, target: str) -> None:
    if not can_transition(current, target):
        raise InvalidReturnTransition(current, target)


def is_terminal(status: str) -> bool:
    return status in TERMINAL


def build_return_items(order_items: list, requested: list) -> list:
    """校验退货明细并生成快照。

    order_items: 订单行对象列表
    requested:   [{"order_item_id": str, "qty": int}]
    退货数量不得超过原订单行数量；空清单视为整单退货。
    返回 [{"order_item_id","product_name","variant_sku","qty","unit_price_cents"}]
    """
    by_id = {it.id: it for it in order_items}
    if not requested:
        return [_return_line(it, it.qty) for it in order_items]

    merged: dict[str, int] = {}
    for row in requested:
        item_id = (row or {}).get("order_item_id") or ""
        qty = int((row or {}).get("qty") or 0)
        if item_id not in by_id:
            raise ValueError(f"order item not in this order: {item_id}")
        if qty <= 0:
            raise ValueError("return qty must be positive")
        merged[item_id] = merged.get(item_id, 0) + qty

    out = []
    for item_id, qty in merged.items():
        it = by_id[item_id]
        if qty > it.qty:
            raise ValueError(
                f"return qty {qty} exceeds ordered {it.qty} for {it.product_name}")
        out.append(_return_line(it, qty))
    return out


def _return_line(item, qty: int) -> dict:
    """退货明细的一行。

    带上 ``line_discount_cents`` / ``line_qty`` 是为了让建议退款额能按**实际
    分摊**推导，而不是按比例近似（B3-1 起这两个值才有意义）。
    """
    return {"order_item_id": item.id, "product_name": item.product_name,
            "variant_sku": getattr(item, "variant_sku", "") or "",
            "qty": int(qty), "unit_price_cents": item.unit_price_cents,
            "line_discount_cents": int(getattr(item, "discount_cents", 0) or 0),
            "line_tax_cents": int(getattr(item, "tax_cents", 0) or 0),
            "line_qty": int(item.qty or 0)}


def refundable_tax_cents(items: list) -> int:
    """退货明细对应的税额（B3-3）。

    买家退货时把货款和税一起拿回来——那笔税是他付的，货退了就不该由他承担。
    历史退货单没有 ``line_tax_cents``，一律返回 0，行为与改动前一致。

    这笔钱**不进商家分账冲回**：税归平台（运费与税不计入结算基数），冲回只用
    行净额。两者必须分开传给 ``accrue_order_refund``，混在一起就会把平台代收
    的税从商家账上扣走。
    """
    from MAPstore.backend.platform_services.shop_tax import _round_div

    total = 0
    for row in items or []:
        line_tax = int(row.get("line_tax_cents") or 0)
        line_qty = int(row.get("line_qty") or 0)
        qty = int(row.get("qty") or 0)
        if line_tax <= 0 or line_qty <= 0 or qty <= 0:
            continue
        # 整行退不走除法，逐件舍入的合计会与该行分摊差一分
        total += (line_tax if qty >= line_qty
                  else _round_div(line_tax * qty, line_qty))
    return total


def suggested_refund_cents(items: list, *, discount_cents: int = 0,
                           subtotal_cents: int = 0,
                           line_alloc_total: int | None = None) -> int:
    """按退货明细算建议退款额（仅商品价，不含运费——运费一般不退）。

    **必须扣掉折扣的分摊份额**：买家用券只付了折后价，按毛单价退就是超退。
    此前不接受折扣参数，折扣订单每退一次都在多退，只被 ``order.total_cents``
    的上限兜住——而那个上限只在退整单时才拦得住。

    折扣份额有两条推导路径，优先级与理由：

    1. **按行实际分摊**（B3-4，需要 ``line_alloc_total``）。下单时的分摊余数
       全甩最后一行，并非等比例，只有落库的行级值才与买家实付对得上。
    2. **按比例近似**（回退）。用于 B3-1 之前下的单——那些订单行上
       ``discount_cents`` 恒为 0。

    ``line_alloc_total`` 是**该订单所有行**的 ``discount_cents`` 之和，由调用
    方给出。只有它恰好等于订单级折扣时才走路径 1。这道校验是必需的而非保险：
    B3-1 之前的订单行级值全是 0，直接按行推导会算出「折扣份额为 0」→ 按毛价
    全额退 → 正是 B0-5 那个超退缺陷原样复发，而且只在老订单上复发，最难发现。
    """
    gross = sum(int(i.get("unit_price_cents") or 0) * int(i.get("qty") or 0)
                for i in items)
    if discount_cents <= 0 or subtotal_cents <= 0 or gross <= 0:
        return gross
    # 与 shop_tax 共用同一套舍入，避免同一条资金链路里两种舍入约定（B3-2 统一）
    from MAPstore.backend.platform_services.shop_tax import _round_div

    if line_alloc_total is not None and int(line_alloc_total) == discount_cents:
        share = 0
        for row in items:
            line_disc = int(row.get("line_discount_cents") or 0)
            line_qty = int(row.get("line_qty") or 0)
            qty = int(row.get("qty") or 0)
            if line_disc <= 0 or line_qty <= 0 or qty <= 0:
                continue
            # 退整行时不走除法，避免逐件舍入后合计与该行分摊差一分
            share += (line_disc if qty >= line_qty
                      else _round_div(line_disc * qty, line_qty))
        return max(0, gross - min(share, discount_cents))

    share = min(_round_div(gross * discount_cents, subtotal_cents),
                discount_cents)
    return max(0, gross - share)
