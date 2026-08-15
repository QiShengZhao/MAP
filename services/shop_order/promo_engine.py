"""订单促销引擎。

C3-1：只搬现网优惠券算法，行为不变。输入是行净额 + 券码；输出是与行对齐
的 ``discount_cents`` 以及拒绝原因。自动规则列表此切片为空，C3-2 再填。

行级分摊必须走 checkout 同一套 ``allocate_discount``（B3）：余数甩最后一行，
部分退款才能对上当初向买家收的钱。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select

from app.domain.models import ShopCoupon


@dataclass
class PromoLine:
    product_id: str
    qty: int
    unit_price_cents: int  # pre-discount


@dataclass
class PromoResult:
    line_discount_cents: list[int]  # aligned with input lines
    coupon_discount_cents: int
    reason: str  # empty = ok


def _money_str(cents: int) -> str:
    return f"{cents / 100:.2f}"


def _coupon_discount(coupon: ShopCoupon, subtotal_cents: int) -> int:
    if coupon.kind == "percent":
        return subtotal_cents * coupon.value // 100
    return coupon.value  # 超出小计由调用方拒绝下单


def _empty(lines: list[PromoLine], reason: str) -> PromoResult:
    return PromoResult(
        line_discount_cents=[0] * len(lines),
        coupon_discount_cents=0,
        reason=reason,
    )


async def apply_promos(db, *, tenant_id, lines, coupon_code="",
                       member_tier="") -> PromoResult:
    """计算本单促销。C3-1 只有券；``member_tier`` 预留给 C3-3，此处忽略。"""
    del member_tier  # C3-3 会员价求值器再读
    lines = list(lines or [])
    code = (coupon_code or "").strip().upper()
    if not code:
        return _empty(lines, "")

    query = select(ShopCoupon).where(ShopCoupon.code == code)
    if tenant_id:
        query = query.where(ShopCoupon.tenant_id == tenant_id)
    coupon = await db.scalar(query)
    if not coupon or not coupon.active:
        return _empty(lines, "优惠券不存在或已停用")
    if coupon.expires_at and coupon.expires_at < datetime.utcnow():
        return _empty(lines, "优惠券已过期")
    if coupon.max_uses and coupon.used_count >= coupon.max_uses:
        return _empty(lines, "优惠券已被领完")

    subtotal = sum(line.unit_price_cents * line.qty for line in lines)
    if subtotal < coupon.min_subtotal_cents:
        return _empty(
            lines, f"需满 {_money_str(coupon.min_subtotal_cents)} 才可使用")

    discount = _coupon_discount(coupon, subtotal)
    from services.shop_order.api import allocate_discount
    rows = [(line.product_id, line.unit_price_cents, line.qty)
            for line in lines]
    return PromoResult(
        line_discount_cents=allocate_discount(rows, discount),
        coupon_discount_cents=discount,
        reason="",
    )
