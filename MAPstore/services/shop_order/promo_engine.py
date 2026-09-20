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

from MAPstore.backend.domain.commerce_order_models import ShopCoupon, ShopPromoRule


@dataclass
class PromoLine:
    product_id: str
    qty: int
    unit_price_cents: int  # pre-discount


@dataclass
class PromoResult:
    line_discount_cents: list[int]  # aligned with input lines
    coupon_discount_cents: int
    auto_discount_cents: int
    reason: str  # empty = ok
    applied_rules: list[str]

    @property
    def total_discount_cents(self) -> int:
        """自动促销 + 优惠券合计（可能大于小计，由调用方封顶）。"""
        return self.auto_discount_cents + self.coupon_discount_cents


@dataclass
class RuleEvaluation:
    discount_cents: int
    reason: str = ""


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
        auto_discount_cents=0,
        reason=reason,
        applied_rules=[],
    )


def _allocate(rows: list, cents: int) -> list[int]:
    """懒加载 B3 分摊函数，避免 promo_engine ↔ api 的模块级循环依赖。"""
    if cents <= 0 or not rows:
        return [0] * len(rows)
    from MAPstore.services.shop_order.api import allocate_discount
    return allocate_discount(rows, cents)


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


def _payload(rule) -> dict:
    return dict(getattr(rule, "payload", None) or {})


def _subtotal(lines: list[PromoLine]) -> int:
    return sum(line.unit_price_cents * line.qty for line in lines)


def _eligible_subtotal(lines: list[PromoLine], product_ids) -> int:
    """可选 product_ids 白名单的小计；为空则整单。"""
    if not product_ids:
        return _subtotal(lines)
    wanted = set(product_ids)
    return sum(line.unit_price_cents * line.qty for line in lines
               if line.product_id in wanted)


def _percent_cut(base: int, percent: int, max_off_cents: int = 0) -> int:
    if base <= 0 or percent <= 0:
        return 0
    cut = base * max(0, min(100, percent)) // 100
    if max_off_cents and cut > max_off_cents:
        return max_off_cents
    return cut


def _threshold_discount(rule, lines, eligible_product_ids=None) -> int:
    p = _payload(rule)
    scoped = p.get("product_ids") or eligible_product_ids
    if _eligible_subtotal(lines, scoped) >= int(p.get("min_cents") or 0):
        return int(p.get("off_cents") or 0)
    return 0


def _step_discount(rule, lines, eligible_product_ids=None) -> int:
    p = _payload(rule)
    step = int(p.get("step_cents") or 0)
    off = int(p.get("off_cents") or 0)
    if step <= 0 or off <= 0:
        return 0
    scoped = p.get("product_ids") or eligible_product_ids
    discount = (_eligible_subtotal(lines, scoped) // step) * off
    cap = int(p.get("max_off_cents") or 0)
    return min(discount, cap) if cap else discount


def _flash_discount(rule, lines) -> int:
    p = _payload(rule)
    base = _eligible_subtotal(lines, p.get("product_ids"))
    return _percent_cut(base, int(p.get("off_percent") or 0),
                        int(p.get("max_off_cents") or 0))


def _member_discount(rule, lines, member_tier: str) -> int:
    p = _payload(rule)
    if (member_tier or "").strip().lower() != str(p.get("tier", "")).lower():
        return 0
    base = _eligible_subtotal(lines, p.get("product_ids"))
    return _percent_cut(base, int(p.get("off_percent") or 0),
                        int(p.get("max_off_cents") or 0))


def _bundle_discount(rule, lines) -> int:
    p = _payload(rule)
    required = list(p.get("product_ids") or [])
    if not required:
        return 0
    present = {line.product_id: line.qty for line in lines}
    for pid in required:
        if present.get(pid, 0) < 1:
            return 0
    return int(p.get("off_cents") or 0)


def _bogo_discount(rule, lines) -> int:
    """买 N 免 M（最便宜的商品免单）——不引入独立赠品行，折扣落在现有行上。

    payload：buy_qty / free_qty 必填；product_ids 可选限定参与商品。
    一组 = buy_qty + free_qty 件，组内最便宜的 free_qty 件免单。
    """
    p = _payload(rule)
    buy_qty = int(p.get("buy_qty") or 0)
    free_qty = int(p.get("free_qty") or 0)
    if buy_qty <= 0 or free_qty <= 0:
        return 0
    wanted = set(p.get("product_ids") or [])
    eligible = [line for line in lines
                if not wanted or line.product_id in wanted]
    total_qty = sum(line.qty for line in eligible)
    groups = total_qty // (buy_qty + free_qty)
    if groups <= 0:
        return 0
    # 把每行拆成单件并按单价升序，取最便宜的 groups * free_qty 件免单
    singles: list[int] = []
    for line in eligible:
        singles.extend([line.unit_price_cents] * line.qty)
    singles.sort()
    free_units = groups * free_qty
    return sum(singles[:free_units])


def evaluate_rule(rule, lines, *, member_tier="", eligible_product_ids=None) -> int:
    """C3-3：六种求值器。金额一律整数分；未知 kind 跳过不报错。"""
    kind = (getattr(rule, "kind", "") or "").strip().lower()
    lines = list(lines or [])
    if kind == "threshold":
        return _threshold_discount(rule, lines, eligible_product_ids)
    if kind == "step":
        return _step_discount(rule, lines, eligible_product_ids)
    if kind == "bogo":
        return _bogo_discount(rule, lines)
    if kind == "bundle":
        return _bundle_discount(rule, lines)
    if kind == "flash":
        return _flash_discount(rule, lines)
    if kind == "member":
        return _member_discount(rule, lines, member_tier)
    return 0


def _activity_scope(rule) -> dict:
    activity = (_payload(rule).get("activity") or {})
    return activity if isinstance(activity, dict) else {}


def _activity_eligible(rule, *, country: str, authenticated: bool,
                       member_tier: str, product_ids: set[str]) -> bool:
    activity = _activity_scope(rule)
    if not activity:
        return True
    scoped_products = {str(item) for item in activity.get("product_ids", [])
                       if str(item).strip()}
    if not scoped_products or not product_ids.intersection(scoped_products):
        return False
    markets = {str(item).strip().upper() for item in
               activity.get("market_countries", []) if str(item).strip()}
    if markets and (not country or country.strip().upper() not in markets):
        return False
    eligibility = activity.get("eligibility") or {}
    if not isinstance(eligibility, dict):
        return False
    if bool(eligibility.get("requires_login")) and not authenticated:
        return False
    tiers = {str(item).strip().casefold() for item in
             eligibility.get("member_tiers", []) if str(item).strip()}
    if tiers and (not member_tier or member_tier.strip().casefold() not in tiers):
        return False
    return True


async def apply_promos(db, *, tenant_id, lines, coupon_code="",
                       member_tier="", country="", authenticated=False) -> PromoResult:
    """计算本单促销。

    自动规则先于优惠券：同一 ``stack_group`` 的规则可叠加；``exclusive=True``
    与任何其他自动规则互斥（priority 小者先，命中后即停）。自动折扣落在
    ``auto_discount_cents``，优惠券落在 ``coupon_discount_cents``；两者分摊到
    行级 ``line_discount_cents``。同一非空 ``stack_group`` 只允许优先级最高的
    首个命中规则参与，空组规则可互相叠加。
    """
    lines = list(lines or [])
    rows = [(line.product_id, line.unit_price_cents, line.qty)
            for line in lines]
    product_ids = {str(line.product_id) for line in lines if line.product_id}
    subtotal = _subtotal(lines)
    auto_total = 0
    applied_rules: list[str] = []
    applied_groups: set[str] = set()
    exclusive_hit = False
    for rule in await load_active_rules(db, tenant_id):
        activity_products = set(_activity_scope(rule).get("product_ids", []))
        if not _activity_eligible(rule, country=country,
                                  authenticated=authenticated,
                                  member_tier=member_tier,
                                  product_ids=product_ids):
            continue
        discount = evaluate_rule(
            rule, lines, member_tier=member_tier,
            eligible_product_ids=activity_products or None)
        if discount <= 0:
            continue
        if exclusive_hit:
            continue
        group = (getattr(rule, "stack_group", "") or "").strip()
        if group and group in applied_groups:
            continue
        if rule.exclusive:
            # 互斥规则与任何其他自动规则不共存。若更高优先级规则已经命中，
            # 当前较低优先级互斥规则跳过；若它最先命中，则立即封盘。
            if applied_rules:
                continue
            auto_total = discount
            applied_rules = [rule.id]
            exclusive_hit = True
            break
        auto_total += discount
        applied_rules.append(rule.id)
        if group:
            applied_groups.add(group)

    auto_total = max(0, min(auto_total, subtotal)) if subtotal else 0

    code = (coupon_code or "").strip().upper()
    if not code:
        line_cuts = _allocate(rows, auto_total)
        return PromoResult(
            line_discount_cents=line_cuts,
            coupon_discount_cents=0,
            auto_discount_cents=auto_total,
            reason="",
            applied_rules=applied_rules,
        )

    query = select(ShopCoupon).where(ShopCoupon.code == code)
    if tenant_id:
        query = query.where(ShopCoupon.tenant_id == tenant_id)
    coupon = await db.scalar(query)
    if not coupon or not coupon.active:
        return _with_auto(lines, rows, auto_total, applied_rules,
                          "优惠券不存在或已停用")
    if coupon.expires_at and coupon.expires_at < datetime.utcnow():
        return _with_auto(lines, rows, auto_total, applied_rules,
                          "优惠券已过期")
    if coupon.max_uses and coupon.used_count >= coupon.max_uses:
        return _with_auto(lines, rows, auto_total, applied_rules,
                          "优惠券已被领完")

    subtotal = sum(line.unit_price_cents * line.qty for line in lines)
    if subtotal < coupon.min_subtotal_cents:
        return _with_auto(lines, rows, auto_total, applied_rules,
                          f"需满 {_money_str(coupon.min_subtotal_cents)} 才可使用")

    coupon_discount = _coupon_discount(coupon, subtotal)
    total_discount = max(0, min(auto_total + coupon_discount, subtotal))
    line_cuts = _allocate(rows, total_discount)
    return PromoResult(
        line_discount_cents=line_cuts,
        coupon_discount_cents=coupon_discount,
        auto_discount_cents=auto_total,
        reason="",
        applied_rules=applied_rules,
    )


def _with_auto(lines, rows, auto_total, applied_rules, reason) -> PromoResult:
    """自动规则已命中但优惠券不可用时，仍返回自动折扣结果。"""
    return PromoResult(
        line_discount_cents=_allocate(rows, auto_total),
        coupon_discount_cents=0,
        auto_discount_cents=auto_total,
        reason=reason,
        applied_rules=applied_rules,
    )


async def create_promo_rule(db, *, tenant_id, name, kind, payload=None,
                            stack_group="", exclusive=False, starts_at=None,
                            ends_at=None, priority=100, active=True):
    """C3-5：服务层创建促销规则。"""
    rule = await insert_promo_rule(
        db, tenant_id=tenant_id, name=name, kind=kind, payload=payload,
        stack_group=stack_group, exclusive=exclusive, starts_at=starts_at,
        ends_at=ends_at, priority=priority, active=active)
    return rule


async def set_promo_active(db, *, rule_id: str, tenant_id: str,
                           active: bool) -> ShopPromoRule | None:
    """C3-5：服务层启停促销规则。租户隔离。"""
    rule = await db.scalar(select(ShopPromoRule).where(
        ShopPromoRule.id == rule_id, ShopPromoRule.tenant_id == tenant_id))
    if rule is None:
        return None
    rule.active = bool(active)
    await db.flush()
    return rule
