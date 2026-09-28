"""二期批次 C · C3-1：抽出促销引擎，钉死现网优惠券算法。

C3-1 只搬家，不算新促销。这些用例把 percent / fixed / 满额 / 过期 / 用尽
的现行为锁住，并要求行级折扣走 B3 的 ``allocate_discount``——部分退款
靠的就是那份余数甩最后一行的分摊。
"""
from datetime import datetime, timedelta

import pytest

from MAPstore.backend.domain.commerce_order_models import ShopCoupon
from MAPstore.services.shop_order.api import allocate_discount
from MAPstore.services.shop_order.promo_engine import (
    PromoLine, apply_promos, create_promo_rule, evaluate_rule,
    insert_promo_rule, load_active_rules, set_promo_active,
)

pytestmark = pytest.mark.asyncio

TENANT = "tenant-promo-c31"


def _line(product_id: str, unit_price_cents: int, qty: int = 1) -> PromoLine:
    return PromoLine(product_id=product_id, qty=qty,
                     unit_price_cents=unit_price_cents)


async def _add_coupon(db, **kw) -> ShopCoupon:
    coupon = ShopCoupon(
        tenant_id=kw.pop("tenant_id", TENANT),
        code=kw.pop("code", "SAVE10").upper(),
        kind=kw.pop("kind", "percent"),
        value=kw.pop("value", 10),
        min_subtotal_cents=kw.pop("min_subtotal_cents", 0),
        max_uses=kw.pop("max_uses", 0),
        used_count=kw.pop("used_count", 0),
        expires_at=kw.pop("expires_at", None),
        active=kw.pop("active", True),
    )
    db.add(coupon)
    await db.flush()
    return coupon


async def _apply(db, lines, code="", tenant_id=TENANT, member_tier=""):
    return await apply_promos(
        db, tenant_id=tenant_id, lines=lines,
        coupon_code=code, member_tier=member_tier)


# ------------------------------------------------------------ 无券 / 空码
async def test_empty_coupon_code_is_ok_with_zero_discount(db_session):
    lines = [_line("a", 1999), _line("b", 500)]
    result = await _apply(db_session, lines, code="")
    assert result.reason == ""
    assert result.coupon_discount_cents == 0
    assert result.line_discount_cents == [0, 0]


# ------------------------------------------------------------ percent / fixed
async def test_percent_coupon_floors_to_integer_cents(db_session):
    """1999 × 10% 向下取整 = 199，与现网 checkout 一致。"""
    await _add_coupon(db_session, code="SAVE10", kind="percent", value=10)
    lines = [_line("cup", 1999)]
    result = await _apply(db_session, lines, code="save10")
    assert result.reason == ""
    assert result.coupon_discount_cents == 199
    assert result.line_discount_cents == [199]


async def test_fixed_coupon_uses_face_value(db_session):
    await _add_coupon(db_session, code="OFF5", kind="fixed", value=500)
    lines = [_line("a", 2000), _line("b", 3000)]
    result = await _apply(db_session, lines, code="OFF5")
    assert result.reason == ""
    assert result.coupon_discount_cents == 500


# ------------------------------------------------------------ 拒绝原因
async def test_unknown_or_inactive_coupon_is_rejected(db_session):
    await _add_coupon(db_session, code="DEAD", active=False)
    missing = await _apply(db_session, [_line("a", 2000)], code="NOPE")
    assert missing.reason == "优惠券不存在或已停用"
    assert missing.coupon_discount_cents == 0
    assert missing.line_discount_cents == [0]

    dead = await _apply(db_session, [_line("a", 2000)], code="DEAD")
    assert dead.reason == "优惠券不存在或已停用"
    assert dead.coupon_discount_cents == 0


async def test_expired_coupon_is_rejected(db_session):
    await _add_coupon(
        db_session, code="OLD", kind="percent", value=20,
        expires_at=datetime.utcnow() - timedelta(days=1))
    result = await _apply(db_session, [_line("a", 5000)], code="OLD")
    assert result.reason == "优惠券已过期"
    assert result.coupon_discount_cents == 0
    assert result.line_discount_cents == [0]


async def test_max_uses_exhausted_is_rejected(db_session):
    await _add_coupon(db_session, code="ONCE", kind="fixed", value=100,
                      max_uses=1, used_count=1)
    result = await _apply(db_session, [_line("a", 5000)], code="ONCE")
    assert result.reason == "优惠券已被领完"
    assert result.coupon_discount_cents == 0


async def test_unlimited_uses_ignores_used_count(db_session):
    """max_uses=0 表示不限次，即使用过很多次也还能用。"""
    await _add_coupon(db_session, code="UNLIM", kind="percent", value=10,
                      max_uses=0, used_count=999)
    result = await _apply(db_session, [_line("a", 1000)], code="UNLIM")
    assert result.reason == ""
    assert result.coupon_discount_cents == 100


async def test_below_min_subtotal_is_rejected(db_session):
    await _add_coupon(db_session, code="SAVE10", kind="percent", value=10,
                      min_subtotal_cents=1000)
    result = await _apply(db_session, [_line("a", 900)], code="SAVE10")
    assert result.reason == "需满 10.00 才可使用"
    assert result.coupon_discount_cents == 0
    assert result.line_discount_cents == [0]


async def test_min_subtotal_is_inclusive(db_session):
    await _add_coupon(db_session, code="SAVE10", kind="percent", value=10,
                      min_subtotal_cents=1000)
    result = await _apply(db_session, [_line("a", 1000)], code="SAVE10")
    assert result.reason == ""
    assert result.coupon_discount_cents == 100


# ------------------------------------------------------------ 分摊
async def test_line_allocation_reuses_b3_allocate_discount(db_session):
    """行级折扣必须是 ``allocate_discount`` 的同一份结果，不能另写一套。"""
    await _add_coupon(db_session, code="OFF10", kind="fixed", value=10)
    lines = [_line("a", 100), _line("b", 100), _line("c", 100)]
    result = await _apply(db_session, lines, code="OFF10")
    rows = [(ln.product_id, ln.unit_price_cents, ln.qty) for ln in lines]
    assert result.line_discount_cents == allocate_discount(rows, 10)
    assert result.line_discount_cents == [3, 3, 4]
    assert sum(result.line_discount_cents) == result.coupon_discount_cents


async def test_qty_multiplies_into_line_net_before_allocation(db_session):
    await _add_coupon(db_session, code="P10", kind="percent", value=10)
    lines = [_line("a", 1000, qty=2), _line("b", 1000, qty=1)]
    result = await _apply(db_session, lines, code="P10")
    # 小计 3000 → 10% = 300；按行净额 2000:1000 分摊
    assert result.coupon_discount_cents == 300
    rows = [(ln.product_id, ln.unit_price_cents, ln.qty) for ln in lines]
    assert result.line_discount_cents == allocate_discount(rows, 300)


# ------------------------------------------------------------ 作用域
async def test_coupon_is_scoped_to_tenant(db_session):
    await _add_coupon(db_session, tenant_id="other", code="MINE",
                      kind="percent", value=50)
    result = await _apply(db_session, [_line("a", 2000)], code="MINE",
                          tenant_id=TENANT)
    assert result.reason == "优惠券不存在或已停用"


async def test_member_tier_is_accepted_but_unused_in_c31(db_session):
    """C3-1 还没有会员价求值器；传入 member_tier 不得改变券计算结果。"""
    await _add_coupon(db_session, code="SAVE10", kind="percent", value=10)
    lines = [_line("a", 2000)]
    plain = await _apply(db_session, lines, code="SAVE10")
    gold = await _apply(db_session, lines, code="SAVE10", member_tier="gold")
    assert gold.coupon_discount_cents == plain.coupon_discount_cents == 200
    assert gold.reason == plain.reason == ""


# ------------------------------------------------------------ HTTP 形状
async def test_validate_endpoint_keeps_current_json_shape(
        client, db_session, monkeypatch):
    # Local Order routers; authority is an explicit Commerce Identity fixture,
    # not a Thor Tenant/User ORM or the legacy mixed app's register/login flow.
    h = {"authorization": "Bearer fixture-manager"}
    created = await client.post("/internal/platform-admin/coupons", headers=h, json={
        "code": "SAVE10", "kind": "percent", "value": 10,
        "min_subtotal_cents": 1000,
    })
    assert created.status_code == 200, created.text

    bh = {"authorization": "Bearer fixture-buyer"}
    missing = await client.post("/v1/shop/coupons/validate", headers=bh,
                                json={"code": "NOPE", "subtotal_cents": 2000})
    assert missing.json() == {
        "ok": False, "discount_cents": 0, "message": "优惠券不存在或已停用",
    }
    short = await client.post("/v1/shop/coupons/validate", headers=bh,
                              json={"code": "SAVE10", "subtotal_cents": 900})
    assert short.json()["ok"] is False
    assert short.json()["discount_cents"] == 0
    assert "需满" in short.json()["message"]
    ok = await client.post("/v1/shop/coupons/validate", headers=bh,
                           json={"code": "save10", "subtotal_cents": 2000})
    assert ok.json() == {"ok": True, "discount_cents": 200, "message": ""}


# ------------------------------------------------------------ C3-2 规则表（求值器仍是空操作）
async def test_threshold_rule_stacks_before_coupon(db_session):
    """自动满减先算，优惠券后算；行级分摊是两者合计。"""
    await _add_coupon(db_session, code="SAVE10", kind="percent", value=10)
    await insert_promo_rule(
        db_session, tenant_id=TENANT, name="满 10 减 2",
        kind="threshold", payload={"min_cents": 1000, "off_cents": 200},
        priority=1, active=True)
    lines = [_line("a", 2000), _line("b", 3000)]
    result = await _apply(db_session, lines, code="SAVE10")
    assert result.reason == ""
    assert result.auto_discount_cents == 200
    assert result.coupon_discount_cents == 500
    rows = [(ln.product_id, ln.unit_price_cents, ln.qty) for ln in lines]
    assert result.total_discount_cents == 700
    assert result.line_discount_cents == allocate_discount(rows, 700)


async def test_threshold_without_coupon_discounts_auto(db_session):
    await insert_promo_rule(
        db_session, tenant_id=TENANT, name="满减",
        kind="threshold", payload={"min_cents": 100, "off_cents": 50})
    result = await _apply(db_session, [_line("a", 2000)], code="")
    assert result.reason == ""
    assert result.coupon_discount_cents == 0
    assert result.auto_discount_cents == 50
    assert result.total_discount_cents == 50
    assert result.line_discount_cents == [50]


async def test_expired_and_inactive_rules_are_not_loaded(db_session):
    now = datetime.utcnow()
    keep = await insert_promo_rule(
        db_session, tenant_id=TENANT, name="进行中",
        kind="threshold", payload={}, priority=10, active=True)
    await insert_promo_rule(
        db_session, tenant_id=TENANT, name="已停用",
        kind="threshold", payload={}, active=False)
    await insert_promo_rule(
        db_session, tenant_id=TENANT, name="已过期",
        kind="threshold", payload={},
        starts_at=now - timedelta(days=10),
        ends_at=now - timedelta(hours=1), active=True)
    await insert_promo_rule(
        db_session, tenant_id=TENANT, name="未开始",
        kind="flash", payload={},
        starts_at=now + timedelta(days=1), active=True)
    await insert_promo_rule(
        db_session, tenant_id="other-tenant", name="别的店",
        kind="threshold", payload={}, active=True)

    loaded = await load_active_rules(db_session, TENANT)
    assert [rule.id for rule in loaded] == [keep.id]


async def test_active_rules_are_ordered_by_priority(db_session):
    """与支付通道相同：priority 小者先。"""
    late = await insert_promo_rule(
        db_session, tenant_id=TENANT, name="后",
        kind="step", payload={}, priority=50)
    early = await insert_promo_rule(
        db_session, tenant_id=TENANT, name="先",
        kind="bogo", payload={}, priority=1)
    mid = await insert_promo_rule(
        db_session, tenant_id=TENANT, name="中",
        kind="bundle", payload={}, priority=10)

    loaded = await load_active_rules(db_session, TENANT)
    assert [rule.id for rule in loaded] == [early.id, mid.id, late.id]


async def test_evaluate_rule_unknown_kind_is_zero():
    class _Rule:
        kind = "unknown-kind"
        payload = {"off_cents": 999}

    assert evaluate_rule(_Rule(), [_line("a", 5000)]) == 0


async def test_unknown_kind_is_skipped_without_error(db_session):
    await insert_promo_rule(
        db_session, tenant_id=TENANT, name="尚未实现",
        kind="not-a-real-kind", payload={"off_cents": 999}, active=True)
    result = await _apply(db_session, [_line("a", 2000)], code="")
    assert result.reason == ""
    assert result.coupon_discount_cents == 0
    assert result.line_discount_cents == [0]


# ------------------------------------------------------------ C3-3 求值器
async def test_step_discount_groups_and_caps(db_session):
    await insert_promo_rule(
        db_session, tenant_id=TENANT, name="满 500 减 100",
        kind="step", payload={"step_cents": 500, "off_cents": 100,
                              "max_off_cents": 250}, priority=1)
    result = await _apply(db_session, [_line("a", 2000)], code="")
    assert result.auto_discount_cents == 250


async def test_flash_discount_percent(db_session):
    await insert_promo_rule(
        db_session, tenant_id=TENANT, name="限时 9 折",
        kind="flash", payload={"off_percent": 10}, priority=1)
    result = await _apply(db_session, [_line("a", 1999)], code="")
    assert result.auto_discount_cents == 199


async def test_member_discount_requires_matching_tier(db_session):
    await insert_promo_rule(
        db_session, tenant_id=TENANT, name="会员价",
        kind="member", payload={"tier": "gold", "off_percent": 20}, priority=1)
    plain = await _apply(db_session, [_line("a", 2000)], code="")
    gold = await _apply(db_session, [_line("a", 2000)], code="",
                        member_tier="gold")
    assert plain.auto_discount_cents == 0
    assert gold.auto_discount_cents == 400


async def test_bundle_discount_requires_all_products(db_session):
    await insert_promo_rule(
        db_session, tenant_id=TENANT, name="套装减 300",
        kind="bundle", payload={"product_ids": ["a", "b"], "off_cents": 300},
        priority=1)
    missing = await _apply(db_session, [_line("a", 2000)], code="")
    full = await _apply(db_session, [_line("a", 2000), _line("b", 3000)],
                        code="")
    assert missing.auto_discount_cents == 0
    assert full.auto_discount_cents == 300


async def test_bogo_discount_is_cheapest_free_units(db_session):
    await insert_promo_rule(
        db_session, tenant_id=TENANT, name="买二免一",
        kind="bogo", payload={"buy_qty": 2, "free_qty": 1}, priority=1)
    lines = [_line("a", 1000, qty=2), _line("b", 2000, qty=1)]
    result = await _apply(db_session, lines, code="")
    # 一组 3 件，免最便宜的 1 件 = 1000
    assert result.auto_discount_cents == 1000
    assert sum(result.line_discount_cents) == 1000


# ------------------------------------------------------------ C3-4 叠加与互斥
async def test_exclusive_rule_wins_and_blocks_others(db_session):
    await insert_promo_rule(
        db_session, tenant_id=TENANT, name="互斥满减",
        kind="threshold", payload={"min_cents": 100, "off_cents": 100},
        priority=1, exclusive=True)
    await insert_promo_rule(
        db_session, tenant_id=TENANT, name="普通折扣",
        kind="flash", payload={"off_percent": 50}, priority=2)
    result = await _apply(db_session, [_line("a", 1000)], code="")
    assert result.auto_discount_cents == 100
    assert result.applied_rules and result.applied_rules[0]


async def test_exclusive_rule_after_others_replaces_them(db_session):
    await insert_promo_rule(
        db_session, tenant_id=TENANT, name="普通折扣",
        kind="flash", payload={"off_percent": 50}, priority=2)
    await insert_promo_rule(
        db_session, tenant_id=TENANT, name="互斥满减",
        kind="threshold", payload={"min_cents": 100, "off_cents": 100},
        priority=1, exclusive=True)
    result = await _apply(db_session, [_line("a", 1000)], code="")
    assert result.auto_discount_cents == 100


async def test_non_exclusive_rules_stack(db_session):
    await insert_promo_rule(
        db_session, tenant_id=TENANT, name="满减",
        kind="threshold", payload={"min_cents": 100, "off_cents": 100},
        priority=1)
    await insert_promo_rule(
        db_session, tenant_id=TENANT, name="九折",
        kind="flash", payload={"off_percent": 10}, priority=2)
    result = await _apply(db_session, [_line("a", 1000)], code="")
    assert result.auto_discount_cents == 200


# ------------------------------------------------------------ C3-5 服务层 API
async def test_create_and_set_promo_rule_service(db_session):
    rule = await create_promo_rule(
        db_session, tenant_id=TENANT, name="满减",
        kind="threshold", payload={"min_cents": 100, "off_cents": 50})
    assert rule.id
    await db_session.flush()
    toggled = await set_promo_active(db_session, rule_id=rule.id,
                                     tenant_id=TENANT, active=False)
    assert toggled.active is False
    other = await set_promo_active(db_session, rule_id=rule.id,
                                   tenant_id="other", active=True)
    assert other is None
