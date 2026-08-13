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
        return [{"order_item_id": it.id, "product_name": it.product_name,
                 "variant_sku": getattr(it, "variant_sku", "") or "",
                 "qty": it.qty, "unit_price_cents": it.unit_price_cents}
                for it in order_items]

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
        out.append({"order_item_id": it.id, "product_name": it.product_name,
                    "variant_sku": getattr(it, "variant_sku", "") or "",
                    "qty": qty, "unit_price_cents": it.unit_price_cents})
    return out


def suggested_refund_cents(items: list, *, discount_cents: int = 0,
                           subtotal_cents: int = 0) -> int:
    """按退货明细算建议退款额（仅商品价，不含运费——运费一般不退）。

    **必须扣掉折扣的分摊份额**：买家用券只付了折后价，按毛单价退就是超退。
    此前不接受折扣参数，折扣订单每退一次都在多退，只被 ``order.total_cents``
    的上限兜住——而那个上限只在退整单时才拦得住。

    分摊按「本次退货毛额 / 订单商品毛额」的比例，是 B0 阶段的**近似**：
    真正的分摊依据是下单时 ``_stripe_items_with_discount`` 的实际结果（余数
    全甩最后一行，并非等比例），那份数据要等 B3-1 落库到
    ``OrderItem.discount_cents`` 才拿得到。届时本函数改读行级值。
    """
    gross = sum(int(i.get("unit_price_cents") or 0) * int(i.get("qty") or 0)
                for i in items)
    if discount_cents <= 0 or subtotal_cents <= 0 or gross <= 0:
        return gross
    # 与 shop_tax 共用同一套舍入，避免同一条资金链路里两种舍入约定（B3-2 统一）
    from app.platform_services.shop_tax import _round_div
    share = min(_round_div(gross * discount_cents, subtotal_cents),
                discount_cents)
    return max(0, gross - share)
