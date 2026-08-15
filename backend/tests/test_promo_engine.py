"""二期批次 C · C3-1：抽出促销引擎，钉死现网优惠券算法。

C3-1 只搬家，不算新促销。这些用例把 percent / fixed / 满额 / 过期 / 用尽
的现行为锁住，并要求行级折扣走 B3 的 ``allocate_discount``——部分退款
靠的就是那份余数甩最后一行的分摊。
"""
from datetime import datetime, timedelta

import pytest

from app.domain.models import ShopCoupon
from services.shop_order.api import allocate_discount
from services.shop_order.promo_engine import PromoLine, apply_promos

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
    from test_shop import _ensure_platform_tenant, _make_admin, _register

    h = await _make_admin(client, db_session)
    await _ensure_platform_tenant(db_session)
    created = await client.post("/v1/platform/coupons", headers=h, json={
        "code": "SAVE10", "kind": "percent", "value": 10,
        "min_subtotal_cents": 1000,
    })
    assert created.status_code == 200, created.text

    _, bh = await _register(client, "promo-val@x.com", "promo-val")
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
