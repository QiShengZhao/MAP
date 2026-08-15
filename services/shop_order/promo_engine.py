"""订单促销引擎。

C3-1：只搬现网优惠券算法，行为不变。输入是行净额 + 券码；输出是与行对齐
的 ``discount_cents`` 以及拒绝原因。

C3-2：加载租户窗口内的 ``shop_promo_rules``（priority 小者先）。求值器仍是
空操作——未知 / 未实现 kind 跳过（0 折扣），不报错。券数学与 C3-1 相同。

行级分摊必须走 checkout 同一套 ``allocate_discount``（B3）：余数甩最后一行，
部分退款才能对上当初向买家收的钱。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import or_, select

from app.domain.models import ShopCoupon, ShopPromoRule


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


async def insert_promo_rule(db, *, tenant_id, name, kind, payload=None,
                            stack_group="", exclusive=False, starts_at=None,
                            ends_at=None, priority=100, active=True):
    """测试 / 服务层写入辅助。C3-5 的 HTTP create_promo_rule 另做。"""
    rule = ShopPromoRule(
        tenant_id=tenant_id, name=name, kind=kind,
        payload=dict(payload or {}), stack_group=stack_group,
        exclusive=exclusive, starts_at=starts_at, ends_at=ends_at,
        priority=priority, active=active,
    )
    db.add(rule)
    await db.flush()
    return rule


async def load_active_rules(db, tenant_id) -> list[ShopPromoRule]:
    """租户当前窗口内的启用规则，按 priority 升序（小者先）。"""
    now = datetime.utcnow()
    query = (select(ShopPromoRule)
             .where(ShopPromoRule.tenant_id == (tenant_id or ""),
                    ShopPromoRule.active.is_(True),
                    or_(ShopPromoRule.starts_at.is_(None),
                        ShopPromoRule.starts_at <= now),
                    or_(ShopPromoRule.ends_at.is_(None),
                        ShopPromoRule.ends_at >= now))
             .order_by(ShopPromoRule.priority, ShopPromoRule.created_at))
    return list((await db.scalars(query)).all())


def evaluate_rule(rule, lines, *, member_tier="") -> int:
    """C3-3 才实现各 kind 求值器。本切片一律 0，未知 kind 也不报错。"""
    del rule, lines, member_tier
    return 0


async def apply_promos(db, *, tenant_id, lines, coupon_code="",
                       member_tier="") -> PromoResult:
    """计算本单促销。C3-2 加载规则但求值器空操作；券路径与 C3-1 相同。"""
    lines = list(lines or [])
    for rule in await load_active_rules(db, tenant_id):
        evaluate_rule(rule, lines, member_tier=member_tier)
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
