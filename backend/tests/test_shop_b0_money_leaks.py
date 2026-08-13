"""二期批次 B · B0：现网资损点的回归测试。

这些不是新功能的测试，是**止血的封条**——每一条对应一处正在漏钱的缺陷
（docs/phase2/batchB-plan.md §2）。任何一条变红都意味着资损缺陷复发，
不是「测试需要更新」。
"""
import pytest
from sqlalchemy import select

from app.domain.models import (Order, OrderItem, Product, ShippingZone,
                               Tenant, PLATFORM_TENANT_SLUG)

pytestmark = pytest.mark.asyncio

ADDR = {"name": "John", "phone": "123", "country": "US", "state": "CA",
        "city": "LA", "line1": "1 Main St", "zip": "90001"}


# ---------------------------------------------------------------- B0-5
# 纯函数，不依赖 DB —— 折扣订单的建议退款额必须扣掉折扣分摊
def test_b0_5_suggested_refund_deducts_discount_share():
    from app.platform_services.shop_rma import suggested_refund_cents

    items = [{"unit_price_cents": 2000, "qty": 2}]      # 毛额 4000
    # 订单商品毛额 5000、折扣 500（10%）→ 本次退货应摊掉 400
    assert suggested_refund_cents(
        items, discount_cents=500, subtotal_cents=5000) == 3600


def test_b0_5_no_discount_behaviour_is_unchanged():
    """无折扣订单必须逐分不变——存量行为不能被这次修复带偏。"""
    from app.platform_services.shop_rma import suggested_refund_cents

    items = [{"unit_price_cents": 2000, "qty": 2}]
    assert suggested_refund_cents(items) == 4000
    assert suggested_refund_cents(items, discount_cents=0,
                                  subtotal_cents=5000) == 4000


def test_b0_5_discount_share_never_exceeds_the_discount():
    """整单退货时摊掉的折扣不能超过订单实际折扣，否则变成少退。"""
    from app.platform_services.shop_rma import suggested_refund_cents

    items = [{"unit_price_cents": 5000, "qty": 1}]
    assert suggested_refund_cents(
        items, discount_cents=500, subtotal_cents=5000) == 4500


def test_b0_5_never_returns_negative():
    from app.platform_services.shop_rma import suggested_refund_cents

    items = [{"unit_price_cents": 100, "qty": 1}]
    assert suggested_refund_cents(
        items, discount_cents=99999, subtotal_cents=100) == 0


# ---------------------------------------------------------------- 夹具
async def _platform_tenant(db):
    pt = await db.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    if not pt:
        pt = Tenant(name="平台自营", slug=PLATFORM_TENANT_SLUG,
                    plan="enterprise")
        db.add(pt)
        await db.flush()
    return pt


async def _seeded_order(db, *, status="paid", total=2000, subtotal=1500,
                        refunded=0):
    """建一条可退款订单（含一行明细与库存），返回 (Order, Product)。"""
    pt = await _platform_tenant(db)
    zone = ShippingZone(tenant_id=pt.id, name="NA", countries=["US"],
                        base_fee_cents=500)
    db.add(zone)
    await db.flush()
    product = Product(tenant_id=pt.id, name="B0 杯子", price_cents=1500,
                      stock=3, zone_id=zone.id, payment_provider="stripe")
    db.add(product)
    await db.flush()
    order = Order(tenant_id=pt.id, user_id="u-b0",
                  order_no=f"SHOP-B0-{status}-{total}-{refunded}",
                  status=status, currency="USD", subtotal_cents=subtotal,
                  shipping_fee_cents=500, total_cents=total,
                  address=ADDR, waffo_order_id="pi_b0",
                  refunded_cents=refunded)
    db.add(order)
    await db.flush()
    db.add(OrderItem(tenant_id=pt.id, order_id=order.id,
                     product_id=product.id, product_name=product.name,
                     unit_price_cents=1500, qty=1))
    await db.commit()
    return order, product


# ---------------------------------------------------------------- B0-2
async def test_b0_2_stripe_partial_refund_is_recorded_not_marked_full(
        db_session):
    """Stripe 后台部分退款：累计已退金额，**不得**置全额 refunded。

    此前只打一条 warning 就置 refunded 且不写 refunded_cents，商家账上留着
    那笔已被退掉的销售额——实打实的资损。
    """
    from services.shop_order.api import reconcile_stripe_refund

    order, _ = await _seeded_order(db_session, status="shipped", total=2000)
    got = await reconcile_stripe_refund(db_session, "pi_b0",
                                        amount_refunded=800, amount_total=2000)
    await db_session.commit()
    await db_session.refresh(order)

    assert got == order.order_no
    assert order.refunded_cents == 800, "部分退款没有累计已退金额"
    assert order.status == "shipped", "部分退款不该把订单置成全额 refunded"


async def test_b0_2_full_refund_still_flips_status(db_session):
    from services.shop_order.api import reconcile_stripe_refund

    order, _ = await _seeded_order(db_session, status="shipped", total=2000)
    await reconcile_stripe_refund(db_session, "pi_b0",
                                  amount_refunded=2000, amount_total=2000)
    await db_session.commit()
    await db_session.refresh(order)
    assert order.refunded_cents == 2000
    assert order.status == "refunded"


async def test_b0_2_redelivery_does_not_double_count(db_session):
    """Stripe 的 amount_refunded 是累计值，重复投递增量为 0 → 幂等。"""
    from services.shop_order.api import reconcile_stripe_refund

    order, _ = await _seeded_order(db_session, status="shipped", total=2000)
    for _ in range(3):
        await reconcile_stripe_refund(db_session, "pi_b0",
                                      amount_refunded=800, amount_total=2000)
        await db_session.commit()
    await db_session.refresh(order)
    assert order.refunded_cents == 800, "重复投递把同一笔退款记了多次"


async def test_b0_2_does_not_double_reverse_what_admin_recorded(db_session):
    """管理端先退、webhook 后到：累计值相同 → 不重复冲账、不改状态。"""
    from services.shop_order.api import reconcile_stripe_refund

    order, _ = await _seeded_order(db_session, status="shipped", total=2000,
                                   refunded=800)
    await reconcile_stripe_refund(db_session, "pi_b0",
                                  amount_refunded=800, amount_total=2000)
    await db_session.commit()
    await db_session.refresh(order)
    assert order.refunded_cents == 800
    assert order.status == "shipped"


# ---------------------------------------------------------------- B0-3
async def test_b0_3_failed_auto_refund_does_not_claim_refunded(db_session,
                                                               monkeypatch):
    """缺货自动退款失败时，订单**不得**显示 refunded。

    此前状态在退款调用之前就置了：退款失败 = 买家钱没回去，订单却显示已退款，
    谁都查不出来。
    """
    from app.platform_services import payment as pay_mod
    from app.platform_services import shop_mail
    from services.shop_order import api as order_api

    order, product = await _seeded_order(db_session, status="cancelled",
                                         total=2000)
    product.stock = 0          # 复活失败 → 走自动退款分支
    await db_session.commit()

    class _Boom:
        async def refund(self, *a, **kw):
            raise RuntimeError("stripe down")

    monkeypatch.setattr(pay_mod, "get_payment_provider", lambda name: _Boom())
    alerted = {}

    async def _alert(o, err):
        alerted["order_no"], alerted["err"] = o.order_no, err

    monkeypatch.setattr(shop_mail, "notify_refund_stuck", _alert)

    assert await order_api.confirm_shop_order(db_session, order.order_no,
                                              "pi_b0") is True
    await db_session.commit()
    await db_session.refresh(order)

    assert order.status == "cancelled", "退款失败却把订单标成了 refunded"
    assert order.refunded_cents == 0
    assert alerted.get("order_no") == order.order_no, "钱卡住了却没有告警"


async def test_b0_3_successful_auto_refund_records_amount(db_session,
                                                          monkeypatch):
    """自动退款成功必须写 refunded_cents，否则会被再退一次（重复退款）。"""
    from app.platform_services import payment as pay_mod
    from services.shop_order import api as order_api

    order, product = await _seeded_order(db_session, status="cancelled",
                                         total=2000)
    product.stock = 0
    await db_session.commit()

    class _Ok:
        async def refund(self, *a, **kw):
            return {"id": "re_ok"}

    monkeypatch.setattr(pay_mod, "get_payment_provider", lambda name: _Ok())

    await order_api.confirm_shop_order(db_session, order.order_no, "pi_b0")
    await db_session.commit()
    await db_session.refresh(order)

    assert order.status == "refunded"
    assert order.refunded_cents == 2000, "已退金额为 0 会导致管理端可以再退一次"
