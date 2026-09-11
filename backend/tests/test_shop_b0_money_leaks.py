"""二期批次 B · B0：现网资损点的回归测试。

这些不是新功能的测试，是**止血的封条**——每一条对应一处正在漏钱的缺陷
（docs/phase2/batchB-plan.md §2）。任何一条变红都意味着资损缺陷复发，
不是「测试需要更新」。
"""
import pytest
from sqlalchemy import select

from thor.domain.models import Tenant, PLATFORM_TENANT_SLUG
from MAPstore.backend.domain.catalog_models import Product
from MAPstore.backend.domain.commerce_order_models import (
    Order,
    OrderItem,
    PaymentRefundReceipt,
    ShippingZone,
)

pytestmark = pytest.mark.asyncio

ADDR = {"name": "John", "phone": "123", "country": "US", "state": "CA",
        "city": "LA", "line1": "1 Main St", "zip": "90001"}


@pytest.fixture(autouse=True)
def _isolated_commerce_service_clients(monkeypatch):
    """Keep this regression file in its explicit, in-process test topology.

    A developer's root ``.env`` may contain production service URLs.  Letting
    those values leak into these direct owner-function tests makes the Order
    code attempt a real Catalog RPC (or hit the production fail-closed local
    shim), so the result depends on process environment rather than the
    regression under test.  The Catalog owner implementation remains the
    authority here; only the transport is replaced with its local owner-side
    transaction helper.  Production settings and service behavior are
    untouched.
    """
    from thor_platform.config import settings
    from thor.platform.infra import service_client
    from MAPstore.services.shop_catalog.internal_api import _adjust_owned_stock

    for name in (
            "PLATFORM_SERVICE_URL", "CATALOG_SERVICE_URL",
            "ORDER_SERVICE_URL", "SUPPORT_SERVICE_URL", "ERP_SERVICE_URL"):
        monkeypatch.setattr(settings, name, "")
    monkeypatch.setattr(service_client, "adjust_stock_local",
                        _adjust_owned_stock)


# ---------------------------------------------------------------- B0-5
# 纯函数，不依赖 DB —— 折扣订单的建议退款额必须扣掉折扣分摊
def test_b0_5_suggested_refund_deducts_discount_share():
    from MAPstore.backend.platform_services.shop_rma import suggested_refund_cents

    items = [{"unit_price_cents": 2000, "qty": 2}]      # 毛额 4000
    # 订单商品毛额 5000、折扣 500（10%）→ 本次退货应摊掉 400
    assert suggested_refund_cents(
        items, discount_cents=500, subtotal_cents=5000) == 3600


def test_b0_5_no_discount_behaviour_is_unchanged():
    """无折扣订单必须逐分不变——存量行为不能被这次修复带偏。"""
    from MAPstore.backend.platform_services.shop_rma import suggested_refund_cents

    items = [{"unit_price_cents": 2000, "qty": 2}]
    assert suggested_refund_cents(items) == 4000
    assert suggested_refund_cents(items, discount_cents=0,
                                  subtotal_cents=5000) == 4000


def test_b0_5_discount_share_never_exceeds_the_discount():
    """整单退货时摊掉的折扣不能超过订单实际折扣，否则变成少退。"""
    from MAPstore.backend.platform_services.shop_rma import suggested_refund_cents

    items = [{"unit_price_cents": 5000, "qty": 1}]
    assert suggested_refund_cents(
        items, discount_cents=500, subtotal_cents=5000) == 4500


def test_b0_5_never_returns_negative():
    from MAPstore.backend.platform_services.shop_rma import suggested_refund_cents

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


async def test_b0_settlement_failure_does_not_abort_payment_confirmation(
        db_session, monkeypatch):
    """A broken settlement table must not strand a paid Stripe order.

    PostgreSQL marks the current transaction aborted after a ProgrammingError.
    The settlement side effect is deliberately best-effort, but that guarantee
    only holds when it is wrapped in a SAVEPOINT and rolled back independently.
    """
    from sqlalchemy.exc import ProgrammingError

    from MAPstore.backend.platform_services import shop_settlement
    from MAPstore.services.shop_order import api as order_api

    order, _ = await _seeded_order(db_session, status="pending_payment")
    failure = ProgrammingError(
        "relation seller_shops does not exist", {},
        RuntimeError("missing settlement table"))

    async def broken_accrual(db, paid_order):
        raise failure

    monkeypatch.setattr(shop_settlement, "accrue_order_paid", broken_accrual)

    assert await order_api.confirm_shop_order(
        db_session, order.order_no, "pi_settlement_failure")
    # This commit is the regression assertion: without the nested rollback,
    # PostgreSQL raises InFailedSQLTransactionError here.
    await db_session.commit()
    await db_session.refresh(order)
    assert order.status == "paid"
    assert order.payment_ref == "pi_settlement_failure"


async def test_stripe_confirmation_rejects_amount_or_currency_mismatch(
        db_session):
    """A signed Checkout event cannot pay a different persisted order."""
    from MAPstore.services.shop_order import api as order_api

    order, _ = await _seeded_order(db_session, status="pending_payment",
                                   total=2000)
    assert not await order_api.confirm_shop_order(
        db_session, order.order_no, "pi_wrong_amount", amount_cents=1999,
        currency="USD")
    assert not await order_api.confirm_shop_order(
        db_session, order.order_no, "pi_wrong_currency", amount_cents=2000,
        currency="EUR")
    assert not await order_api.confirm_shop_order(
        db_session, order.order_no, "", amount_cents=2000,
        currency="USD")
    await db_session.refresh(order)
    assert order.status == "pending_payment"


async def test_legacy_confirmation_without_webhook_facts_remains_compatible(
        db_session):
    """Existing three-argument Waffo/scheduler callers still confirm orders."""
    from MAPstore.services.shop_order import api as order_api

    order, _ = await _seeded_order(db_session, status="pending_payment",
                                   total=2000)
    assert await order_api.confirm_shop_order(
        db_session, order.order_no, "waffo_legacy")
    await db_session.refresh(order)
    assert order.status == "paid"


# ---------------------------------------------------------------- B0-2
async def test_b0_2_stripe_partial_refund_is_recorded_not_marked_full(
        db_session):
    """Stripe 后台部分退款：累计已退金额，**不得**置全额 refunded。

    此前只打一条 warning 就置 refunded 且不写 refunded_cents，商家账上留着
    那笔已被退掉的销售额——实打实的资损。
    """
    from MAPstore.services.shop_order.api import reconcile_stripe_refund

    order, _ = await _seeded_order(db_session, status="shipped", total=2000)
    got = await reconcile_stripe_refund(db_session, "pi_b0",
                                        amount_refunded=800, amount_total=2000)
    await db_session.commit()
    await db_session.refresh(order)

    assert got == order.order_no
    assert order.refunded_cents == 800, "部分退款没有累计已退金额"
    # B1-4 起部分退款显式标成 partially_refunded（此前保持原状态，客服只能靠翻
    # refunded_cents 才知道退过钱）。本条守的仍是同一件事：**不许当成全额退款**。
    assert order.status == "partially_refunded"
    assert order.status != "refunded", "部分退款不该把订单置成全额 refunded"


async def test_b0_2_full_refund_still_flips_status(db_session):
    from MAPstore.services.shop_order.api import reconcile_stripe_refund

    order, _ = await _seeded_order(db_session, status="shipped", total=2000)
    await reconcile_stripe_refund(db_session, "pi_b0",
                                  amount_refunded=2000, amount_total=2000)
    await db_session.commit()
    await db_session.refresh(order)
    assert order.refunded_cents == 2000
    assert order.status == "refunded"


async def test_b0_2_redelivery_does_not_double_count(db_session):
    """Stripe 的 amount_refunded 是累计值，重复投递增量为 0 → 幂等。"""
    from MAPstore.services.shop_order.api import reconcile_stripe_refund

    order, _ = await _seeded_order(db_session, status="shipped", total=2000)
    for _ in range(3):
        await reconcile_stripe_refund(db_session, "pi_b0",
                                      amount_refunded=800, amount_total=2000)
        await db_session.commit()
    await db_session.refresh(order)
    assert order.refunded_cents == 800, "重复投递把同一笔退款记了多次"


async def test_b0_2_does_not_double_reverse_what_admin_recorded(db_session):
    """管理端先退、webhook 后到：累计值相同 → 不重复冲账、不改状态。"""
    from MAPstore.services.shop_order.api import reconcile_stripe_refund

    order, _ = await _seeded_order(db_session, status="shipped", total=2000,
                                   refunded=800)
    await reconcile_stripe_refund(db_session, "pi_b0",
                                  amount_refunded=800, amount_total=2000)
    await db_session.commit()
    await db_session.refresh(order)
    assert order.refunded_cents == 800
    assert order.status == "shipped"


async def test_b0_2_stripe_refund_reconcile_records_refundable_tax(
        db_session):
    """Stripe-side refunds must leave the same tax-credit trail as admin refunds.

    A dashboard/API refund reaches the order through ``charge.refunded`` rather
    than the admin executor.  Omitting ``refunded_tax_cents`` there means the
    buyer gets the money back but the platform still reports the original
    collected tax to its filing/reconciliation job.
    """
    from MAPstore.services.shop_order.api import reconcile_stripe_refund

    order, _ = await _seeded_order(db_session, status="shipped", total=2200)
    order.tax_cents = 200
    order.tax_rate_bps = 1000
    await db_session.commit()

    await reconcile_stripe_refund(db_session, "pi_b0",
                                  amount_refunded=1100, amount_total=2200)
    await db_session.commit()
    await db_session.refresh(order)
    assert order.refunded_cents == 1100
    assert order.refunded_tax_cents == 100

    await reconcile_stripe_refund(db_session, "pi_b0",
                                  amount_refunded=2200, amount_total=2200)
    await db_session.commit()
    await db_session.refresh(order)
    assert order.refunded_cents == 2200
    assert order.refunded_tax_cents == 200


async def test_b0_2_stripe_refund_reconcile_rejects_amount_mismatch(
        db_session):
    """A provider amount mismatch must not mutate order money state."""
    from MAPstore.services.shop_order.api import reconcile_stripe_refund

    order, _ = await _seeded_order(db_session, status="shipped", total=2000)
    with pytest.raises(RuntimeError, match="does not match order total"):
        await reconcile_stripe_refund(db_session, "pi_b0",
                                      amount_refunded=1000,
                                      amount_total=1999)
    await db_session.rollback()
    await db_session.refresh(order)
    assert order.refunded_cents == 0
    assert order.status == "shipped"


# ---------------------------------------------------------------- B0-3
async def test_b0_3_failed_auto_refund_does_not_claim_refunded(db_session,
                                                               monkeypatch):
    """缺货自动退款失败时，订单**不得**显示 refunded。

    此前状态在退款调用之前就置了：退款失败 = 买家钱没回去，订单却显示已退款，
    谁都查不出来。
    """
    from MAPstore.backend.platform_services import payment as pay_mod
    from MAPstore.backend.platform_services import shop_mail
    from MAPstore.services.shop_order import api as order_api

    order, product = await _seeded_order(db_session, status="cancelled",
                                         total=2000)
    product.stock = 0          # 复活失败 → 走自动退款分支
    await db_session.commit()

    class _Boom:
        async def refund(self, *a, **kw):
            raise RuntimeError("stripe down")

    async def _fake_boom(db, name="", **kw):
        return _Boom()

    monkeypatch.setattr(pay_mod, "get_payment_provider", _fake_boom)
    alerted = {}

    async def _alert(o, err):
        alerted["order_no"], alerted["err"] = o.order_no, err

    monkeypatch.setattr(shop_mail, "notify_refund_stuck", _alert)

    assert await order_api.confirm_shop_order(db_session, order.order_no,
                                              "pi_b0") is False
    await db_session.commit()
    await db_session.refresh(order)

    assert order.status == "cancelled", "退款失败却把订单标成了 refunded"
    assert order.refunded_cents == 0
    assert alerted.get("order_no") == order.order_no, "钱卡住了却没有告警"


async def test_b0_3_pending_auto_refund_is_not_acked_or_booked(db_session,
                                                               monkeypatch):
    """A created-but-pending Stripe refund keeps payment reconciliation open."""
    from MAPstore.backend.platform_services import payment as pay_mod
    from MAPstore.backend.platform_services import shop_mail
    from MAPstore.services.shop_order import api as order_api

    order, product = await _seeded_order(db_session, status="cancelled",
                                         total=2000)
    product.stock = 0
    await db_session.commit()

    class _Pending:
        async def refund(self, *args, **kwargs):
            return {"id": "re_pending", "status": "pending"}

        async def retrieve_refund(self, refund_id):
            return {"id": refund_id, "status": "pending"}

    async def _fake_pending(db, name="", **kwargs):
        return _Pending()

    monkeypatch.setattr(pay_mod, "get_payment_provider", _fake_pending)
    alerts = []

    async def _alert(o, err):
        alerts.append((o.order_no, err))

    monkeypatch.setattr(shop_mail, "notify_refund_stuck", _alert)

    assert await order_api.confirm_shop_order(
        db_session, order.order_no, "pi_pending") is False
    await db_session.refresh(order)
    assert order.status == "cancelled"
    assert int(order.refunded_cents or 0) == 0
    assert order.payment_ref == "pi_pending"
    assert alerts and alerts[0][0] == order.order_no


async def test_payment_confirmation_reconciles_when_cancel_wins_first(
        db_session, monkeypatch):
    """A cancel-winning CAS must be reloaded, not blindly ACKed as paid."""
    from MAPstore.services.shop_order import api as order_api
    from MAPstore.services.shop_order import order_statemachine as osm

    order, product = await _seeded_order(db_session, status="pending_payment")
    real_transition = osm.transition
    injected_cancel = False

    async def cancel_first(db, row, to_status, **kwargs):
        nonlocal injected_cancel
        if to_status == osm.PAID and not injected_cancel:
            injected_cancel = True
            await real_transition(db, row, osm.CANCELLED,
                                  reason="deterministic cancel winner")
            # Mirror the buyer-cancel endpoint's side effect before the
            # payment callback observes the committed cancellation.
            await order_api._restock_order(db, row)
            await db.commit()
            raise osm.StaleOrderTransition(row.order_no, osm.PENDING_PAYMENT)
        return await real_transition(db, row, to_status, **kwargs)

    monkeypatch.setattr(osm, "transition", cancel_first)
    found = await order_api.confirm_shop_order(
        db_session, order.order_no, "pi_cancel_race",
        amount_cents=order.total_cents, currency=order.currency)

    assert found is True
    await db_session.refresh(order)
    await db_session.refresh(product)
    assert order.status == "paid"
    assert order.payment_ref == "pi_cancel_race"
    assert product.stock == 3


async def test_buyer_cancel_does_not_restock_when_payment_wins_first(
        db_session, monkeypatch):
    """The losing cancel request returns 409 and preserves the paid inventory."""
    from types import SimpleNamespace

    from fastapi import HTTPException
    from MAPstore.services.shop_order import api as order_api
    from MAPstore.services.shop_order import order_statemachine as osm

    order, product = await _seeded_order(db_session, status="pending_payment")
    real_transition = osm.transition

    async def payment_first(db, row, to_status, **kwargs):
        if to_status == osm.CANCELLED:
            await real_transition(
                db, row, osm.PAID, reason="deterministic payment winner",
                extra={"payment_ref": "pi_webhook_winner",
                       "waffo_order_id": "pi_webhook_winner",
                       "payment_provider": "stripe"})
            await db.commit()
            raise osm.StaleOrderTransition(row.order_no, osm.PENDING_PAYMENT)
        return await real_transition(db, row, to_status, **kwargs)

    monkeypatch.setattr(osm, "transition", payment_first)
    with pytest.raises(HTTPException) as exc:
        await order_api.cancel_order(
            order.id, auth=SimpleNamespace(user_id=order.user_id), db=db_session)
    assert exc.value.status_code == 409
    await db_session.refresh(order)
    await db_session.refresh(product)
    assert order.status == "paid"
    assert order.payment_ref == "pi_webhook_winner"
    assert product.stock == 3


async def test_b0_3_successful_auto_refund_records_amount(db_session,
                                                          monkeypatch):
    """自动退款成功必须写 refunded_cents，否则会被再退一次（重复退款）。"""
    from MAPstore.backend.platform_services import payment as pay_mod
    from MAPstore.services.shop_order import api as order_api

    order, product = await _seeded_order(db_session, status="cancelled",
                                         total=2000)
    product.stock = 0
    await db_session.commit()

    class _Ok:
        async def refund(self, *a, **kw):
            return {"id": "re_ok", "status": "succeeded",
                    "amount": 2000, "currency": "USD",
                    "payment_intent": "pi_b0"}

    async def _fake_ok(db, name="", **kw):
        return _Ok()

    monkeypatch.setattr(pay_mod, "get_payment_provider", _fake_ok)

    await order_api.confirm_shop_order(db_session, order.order_no, "pi_b0")
    await db_session.commit()
    await db_session.refresh(order)

    assert order.status == "refunded"
    assert order.refunded_cents == 2000, "已退金额为 0 会导致管理端可以再退一次"
    receipt = await db_session.scalar(select(PaymentRefundReceipt).where(
        PaymentRefundReceipt.order_id == order.id))
    assert receipt is not None
    assert (receipt.provider_refund_id, receipt.amount_cents,
            receipt.payment_ref, receipt.source) == (
                "re_ok", 2000, "pi_b0", "order_execution")


# ---------------------------------------------------------------- B0-4
# 分账冲回口径：退款金额本身不携带构成信息，必须由调用方告知商品部分
_SUB, _TAX, _SHIP = 10000, 1900, 500        # 含 19% VAT 的典型欧盟订单
_TOTAL = _SUB + _TAX + _SHIP                # 12400
_RATE = 1000                                # 抽成 10%


async def _settled_seller_order(db, slug: str, *, discount=0, refunded=0):
    """建一条已计提分账的商家订单，返回 (Order, seller_tenant_id)。"""
    from thor.domain.models import SellerShop
    from MAPstore.backend.platform_services.shop_settlement import accrue_order_paid

    seller = Tenant(name=f"商家 {slug}", slug=slug, plan="pro")
    db.add(seller)
    await db.flush()
    db.add(SellerShop(tenant_id=seller.id, store_name=slug, store_slug=slug,
                      status="active", commission_rate_bps=_RATE))
    order = Order(tenant_id=seller.id, seller_tenant_id=seller.id,
                  user_id="u-b04", order_no=f"SHOP-B04-{slug}",
                  status="paid", currency="EUR",
                  subtotal_cents=_SUB, discount_cents=discount,
                  shipping_fee_cents=_SHIP,
                  total_cents=_TOTAL - discount, address=ADDR,
                  waffo_order_id=f"pi_{slug}", refunded_cents=refunded)
    db.add(order)
    await db.flush()
    await accrue_order_paid(db, order)
    await db.commit()
    return order, seller.id


async def test_b0_4_rma_goods_refund_reverses_full_goods_not_a_ratio(
        db_session):
    """RMA 退纯商品价 → 必须冲回**全部**商品净额，而不是占总额的比例。

    此前按 退款额/total_cents 的比例冲回：含 19% VAT 与运费的订单，买家把货
    全退了、钱也退了，商家账上却还留着约 16% 的虚假销售额，变成可提现余额。
    """
    from MAPstore.backend.platform_services.shop_settlement import (accrue_order_refund,
                                                       seller_balance)

    order, stid = await _settled_seller_order(db_session, "b0-4-rma")
    # 退货只退商品价（不退运费与税），调用方知道构成 → 显式传 goods_cents
    await accrue_order_refund(db_session, order, _SUB, event_key=str(_SUB),
                              goods_cents=_SUB)
    await db_session.commit()

    bal = await seller_balance(db_session, stid)
    assert bal["refund_cents"] == _SUB, (
        f"应冲回全部商品净额 {_SUB}，实际 {bal['refund_cents']}"
        "（按比例切一刀只会冲回 8065）")
    assert bal["balance_cents"] == 0, "商家余额里还留着虚假销售额"


async def test_b0_4_proportional_fallback_kept_when_composition_unknown(
        db_session):
    """不传 goods_cents 时保持按比例分摊——Stripe webhook 只知道金额。

    这条不是「容忍旧错」：webhook 场景下平台确实无从得知退款构成，按比例是
    可得的最好估计。改动的是「明明知道构成却不用」的那条路径。
    """
    from MAPstore.backend.platform_services.shop_settlement import (accrue_order_refund,
                                                       seller_balance)

    order, stid = await _settled_seller_order(db_session, "b0-4-prop")
    await accrue_order_refund(db_session, order, _SUB, event_key=str(_SUB))
    await db_session.commit()

    bal = await seller_balance(db_session, stid)
    assert bal["refund_cents"] == round(_SUB * _SUB / _TOTAL)


async def test_b0_4_full_money_refund_clears_base_exactly(db_session):
    """钱退满 → 商品净额必须冲平，不留舍入残渣。"""
    from MAPstore.backend.platform_services.shop_settlement import (accrue_order_refund,
                                                       seller_balance)

    order, stid = await _settled_seller_order(db_session, "b0-4-full")
    order.refunded_cents = _TOTAL
    await accrue_order_refund(db_session, order, _TOTAL,
                              event_key=str(_TOTAL))
    await db_session.commit()

    bal = await seller_balance(db_session, stid)
    assert bal["refund_cents"] == _SUB
    assert bal["balance_cents"] == 0


async def test_b0_4_cumulative_reversal_never_exceeds_accrued_base(db_session):
    """多次部分退累计冲回不得超过原计提基数，否则商家余额被冲成负数。"""
    from MAPstore.backend.platform_services.shop_settlement import (accrue_order_refund,
                                                       seller_balance)

    order, stid = await _settled_seller_order(db_session, "b0-4-multi")
    # 三次都声称退了全部商品额——第二、三次应被余额夹住，不再重复冲回
    for i in range(3):
        await accrue_order_refund(db_session, order, _SUB,
                                  event_key=f"k{i}", goods_cents=_SUB)
    await db_session.commit()

    bal = await seller_balance(db_session, stid)
    assert bal["refund_cents"] == _SUB, "累计冲回超出了计提基数"
    assert bal["balance_cents"] == 0


async def test_b0_4_commission_reversal_uses_accrued_rate_snapshot(db_session):
    """抽成冲回按**下单时快照的费率**算，不是店铺当前费率。

    费率若在下单与售后之间被调整过，按新费率冲回会与当初计提的抽成对不上，
    差额永久留在台账里。
    """
    from sqlalchemy import select as _select

    from thor.domain.models import SellerShop
    from MAPstore.backend.platform_services.shop_settlement import (accrue_order_refund,
                                                       seller_balance)

    order, stid = await _settled_seller_order(db_session, "b0-4-rate")
    shop = await db_session.scalar(_select(SellerShop).where(
        SellerShop.tenant_id == stid))
    shop.commission_rate_bps = 2500          # 售后之前平台上调了抽成
    await db_session.commit()

    order.refunded_cents = _TOTAL
    await accrue_order_refund(db_session, order, _TOTAL,
                              event_key=str(_TOTAL))
    await db_session.commit()

    bal = await seller_balance(db_session, stid)
    assert bal["commission_refund_cents"] == bal["commission_cents"], (
        "返还的抽成与计提的抽成对不上——用了变更后的费率")
    assert bal["balance_cents"] == 0


# --- 存量差异报表的纯函数（上线前置，见 scripts/settlement_variance_report.py）
def test_b0_4_variance_report_quantifies_the_vat_gap():
    from scripts.settlement_variance_report import recompute_reversal

    old_back, _, new_back, _ = recompute_reversal(
        subtotal_cents=_SUB, discount_cents=0, total_cents=_TOTAL,
        refunded_cents=_SUB, rate_bps=_RATE, rma_goods_cents=_SUB)
    assert old_back == round(_SUB * _SUB / _TOTAL) == 8065
    assert new_back == _SUB
    assert new_back - old_back == 1935      # 每笔此类订单的虚假销售额


def test_b0_4_variance_report_reports_no_gap_for_plain_full_refund():
    """无税无运费的整单退：新旧口径本就一致，不该被报成差异。"""
    from scripts.settlement_variance_report import recompute_reversal

    old_back, old_fee, new_back, new_fee = recompute_reversal(
        subtotal_cents=10000, discount_cents=0, total_cents=10000,
        refunded_cents=10000, rate_bps=_RATE, rma_goods_cents=None)
    assert (old_back, old_fee) == (new_back, new_fee) == (10000, 1000)


# ---------------------------------------------------------------- B0-1
# 含税报价：前台展示净价，下单侧却把它当含税价倒推 VAT，
# 而结算基数取含 VAT 的全额 → 平台在替这笔价内税垫钱。
class _Rule:
    """TaxRule 替身（compute_tax 只按属性名取值）。"""

    def __init__(self, **kw):
        self.rate_bps = kw.get("rate_bps", 1900)
        self.duty_rate_bps = 0
        self.incoterm = kw.get("incoterm", "DDP")
        self.price_includes_tax = kw.get("price_includes_tax", True)
        self.shipping_taxable = kw.get("shipping_taxable", True)
        self.de_minimis_cents = 0
        self.de_minimis_waives_tax = False
        self.kind = "vat"
        self.tax_id = ""


def _captured_warnings(country: str, tax, subtotal: int) -> list[str]:
    """直接在目标 logger 上挂 handler 收告警。

    不用 pytest 的 caplog：它挂在 root 上，依赖记录从 ``api.shop`` 一路传播
    上去。全量跑时 app 的日志配置已被初始化，传播链可能已被改掉——于是同一条
    用例单独跑绿、全量跑红。挂到目标 logger 本身就没有这个依赖。
    """
    import logging

    from MAPstore.services.shop_order.api import _warn_inclusive_price_tax_gap
    from MAPstore.services.shop_order.api import log as shop_log

    got: list[str] = []

    class _Cap(logging.Handler):
        def emit(self, record):
            got.append(record.getMessage())

    handler = _Cap(level=logging.WARNING)
    prev_level, prev_disabled = shop_log.level, shop_log.disabled
    shop_log.addHandler(handler)
    shop_log.setLevel(logging.WARNING)
    shop_log.disabled = False
    try:
        _warn_inclusive_price_tax_gap(country, tax, subtotal)
    finally:
        shop_log.removeHandler(handler)
        shop_log.setLevel(prev_level)
        shop_log.disabled = prev_disabled
    return got


def test_b0_1_inclusive_price_order_is_flagged():
    """含税报价且确有税额 → 必须留痕，否则漏了多少永远说不清。"""
    from MAPstore.backend.platform_services.shop_tax import compute_tax

    tax = compute_tax(_Rule(), 10000, 500)
    assert tax.payable_cents == 0, "含税报价不该再往应付金额上加税"
    assert tax.tax_cents > 0

    got = _captured_warnings("DE", tax, 10000)
    assert len(got) == 1
    assert "B0-1" in got[0] and "DE" in got[0]


def test_b0_1_exclusive_price_order_is_not_flagged():
    """不含税报价（美式）本就在结算时另加税，没有敞口，不该误报。"""
    from MAPstore.backend.platform_services.shop_tax import compute_tax

    tax = compute_tax(_Rule(price_includes_tax=False), 10000, 500)
    assert tax.payable_cents == tax.tax_cents > 0
    assert _captured_warnings("US", tax, 10000) == []


def test_b0_1_exposure_detector_matches_inclusive_ddp():
    """敞口判定从订单快照反推，不依赖可能已被改过的税规配置。"""
    from scripts.inclusive_tax_exposure_report import is_inclusive_ddp_order

    # 含税 DDP：税额没进应付金额 → 是敞口
    assert is_inclusive_ddp_order(
        incoterm="DDP", tax_cents=1597, subtotal_cents=10000,
        shipping_fee_cents=500, discount_cents=0, duty_cents=0,
        total_cents=10500)


def test_b0_1_exposure_detector_excludes_exclusive_and_ddu():
    from scripts.inclusive_tax_exposure_report import is_inclusive_ddp_order

    # 不含税 DDP：税额已加进应付 → 平台代收了，不是敞口
    assert not is_inclusive_ddp_order(
        incoterm="DDP", tax_cents=1995, subtotal_cents=10000,
        shipping_fee_cents=500, discount_cents=0, duty_cents=0,
        total_cents=12495)
    # DDU：税由承运商向买家收，平台既不代收也不申报 → 不是平台敞口
    assert not is_inclusive_ddp_order(
        incoterm="DDU", tax_cents=1995, subtotal_cents=10000,
        shipping_fee_cents=500, discount_cents=0, duty_cents=0,
        total_cents=10500)
