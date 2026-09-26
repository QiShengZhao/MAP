"""二期批次 B · B3-5：部分退款的资损封条（端到端）。

前面几批测的是分摊函数本身；这一批走**真链路**——下单、付款、退款、分账冲回
一路跑完，断言的是钱。纯函数正确而链路仍然漏钱是完全可能的：函数拼装的顺序、
传参的口径、幂等键的取法，任何一环错了都不会让单元测试变红。

四条主线（对应计划 §5.2 的 B3-5）：折扣订单部分退、含税订单部分退、多次部分
退累计不超退、并发部分退。
"""
import asyncio
import json
from uuid import uuid4
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

# 显式导入 ERP 模型：下单会同步库存到 ERP，而 erp_* 表只有在某个测试模块把
# erp_models 导进来、其表进入 Base.metadata 之后才会被 create_all 建出来。
# 不写这一行，本文件单独跑时会因 "no such table: erp_warehouses" 全红，
# 跟着全量跑却是绿的——这种「只在单独跑时失败」最难查。
from MAPstore.backend.domain import erp_models  # noqa: F401
from thor.domain.models import SellerShop
from MAPstore.backend.domain.commerce_order_models import (
    Order,
    OrderItem,
    PaymentRefundReceipt,
    SellerLedgerEntry,
    ShippingZone,
    TaxRule,
)
from MAPstore.backend.platform_services.shop_settlement import (COMMISSION,
                                                   COMMISSION_REFUND, REFUND,
                                                   SALE)

from test_shop_round6 import (ADDR, _make_admin, _patch_stripe, _register,
                              _setup_shop)

pytestmark = pytest.mark.asyncio


async def _refund_as_seller(db_session, order, amount_cents: int = 0):
    """Exercise the authenticated Order-owned ERP refund endpoint.

    Platform compatibility URLs intentionally reject commerce writes.  This
    helper calls the ERP-facing RPC with its service token and the order's
    seller tenant scope; it does not grant a platform actor store authority.
    """
    from thor_platform.config import settings
    from MAPstore.runtime.internal_service_auth import build_internal_context_headers
    from MAPstore.services.shop_order.main import app as order_app

    tenant_id = order.seller_tenant_id or order.tenant_id
    path = f"/internal/orders/{order.id}/refund"
    signed = build_internal_context_headers(
        method="POST", path=path, tenant_id=tenant_id,
        operator_id="test-seller-operator", amount_cents=amount_cents)
    async with AsyncClient(transport=ASGITransport(app=order_app),
                           base_url="http://shop-order") as seller:
        return await seller.post(
            path, params={"tenant_id": tenant_id},
            headers={"X-Internal-Token": settings.INTERNAL_TOKEN, **signed},
            json={"amount_cents": amount_cents})


async def test_direct_refund_rejects_legacy_token_without_signed_context(client):
    """A shared internal token alone must not authorize a money-moving RPC."""
    from thor_platform.config import settings
    from MAPstore.services.shop_order.main import app as order_app

    async with AsyncClient(transport=ASGITransport(app=order_app),
                           base_url="http://shop-order") as seller:
        response = await seller.post(
            "/internal/orders/nonexistent/refund",
            params={"tenant_id": "seller-1"},
            headers={"X-Internal-Token": settings.INTERNAL_TOKEN},
            json={"amount_cents": 1})
    assert response.status_code == 403


async def test_direct_refund_binds_amount_to_signed_erp_context(client):
    from thor_platform.config import settings
    from MAPstore.runtime.internal_service_auth import build_internal_context_headers
    from MAPstore.services.shop_order.main import app as order_app

    path = "/internal/orders/nonexistent/refund"
    headers = build_internal_context_headers(
        method="POST", path=path, tenant_id="seller-1",
        operator_id="erp-operator-1", amount_cents=10)
    headers["X-Internal-Token"] = settings.INTERNAL_TOKEN
    async with AsyncClient(transport=ASGITransport(app=order_app),
                           base_url="http://shop-order") as seller:
        mismatched = await seller.post(
            path, params={"tenant_id": "seller-1"}, headers=headers,
            json={"amount_cents": 11})
        assert mismatched.status_code == 403
        wrong_tenant_headers = build_internal_context_headers(
            method="POST", path=path, tenant_id="seller-2",
            operator_id="erp-operator-1", amount_cents=10)
        wrong_tenant_headers["X-Internal-Token"] = settings.INTERNAL_TOKEN
        wrong_tenant = await seller.post(
            path, params={"tenant_id": "seller-1"},
            headers=wrong_tenant_headers, json={"amount_cents": 10})
        assert wrong_tenant.status_code == 403
        valid_headers = build_internal_context_headers(
            method="POST", path=path, tenant_id="seller-1",
            operator_id="erp-operator-1", amount_cents=10)
        valid_headers["X-Internal-Token"] = settings.INTERNAL_TOKEN
        authorized = await seller.post(
            path, params={"tenant_id": "seller-1"}, headers=valid_headers,
            json={"amount_cents": 10})
    assert authorized.status_code == 404  # authorization passed; order absent


async def test_legacy_platform_admin_refund_cannot_bypass_signed_erp_route(client):
    from thor_platform.config import settings
    from MAPstore.services.shop_order.main import app as order_app

    async with AsyncClient(transport=ASGITransport(app=order_app),
                           base_url="http://shop-order") as seller:
        response = await seller.post(
            "/internal/platform-admin/orders/nonexistent/refund",
            params={"tenant_id": "seller-1"},
            headers={"X-Internal-Token": settings.INTERNAL_TOKEN},
            json={"amount_cents": 1})
    assert response.status_code == 403


async def test_platform_refund_mutation_is_denied_to_platform_admin(
        client, db_session):
    """The retired platform write URL cannot confer a store refund authority."""
    admin = await _make_admin(client, db_session)
    response = await client.post(
        "/v1/platform/orders/nonexistent/refund", headers=admin,
        json={"amount_cents": 1})
    assert response.status_code == 403
    assert response.json()["detail"] == (
        "store operations require a dedicated store account")


async def test_refund_settlement_failure_is_not_swallowed(monkeypatch):
    """A ledger failure must roll back local refund state and remain retryable."""
    from types import SimpleNamespace

    from MAPstore.backend.platform_services import shop_settlement
    from MAPstore.services.shop_order.api import refund_settlement

    async def fail(*args, **kwargs):
        raise RuntimeError("ledger unavailable")

    monkeypatch.setattr(shop_settlement, "accrue_order_refund", fail)
    order = SimpleNamespace(order_no="SHOP-LEDGER-FAIL")
    with pytest.raises(RuntimeError, match="ledger unavailable"):
        await refund_settlement(object(), order, 100, "100")


async def _as_seller_shop(db_session, product, rate_bps=1000):
    """把商品所属租户注册成有抽成的卖家店铺，让分账台账真正动起来。

    平台自营店铺（store_slug == "platform"）不进台账，用它测分账等于什么都
    没测——accrue_order_paid 会直接 skip。
    """
    shop = SellerShop(tenant_id=product.tenant_id, store_slug="b3-seller",
                      store_name="B3 卖家", status="active",
                      commission_rate_bps=rate_bps)
    db_session.add(shop)
    await db_session.commit()
    return shop


async def _paid_order(client, db_session, monkeypatch, headers, product,
                      qty=1, status="paid"):
    """Build an Order-owned refund fixture without bypassing provider checks.

    The public checkout path now correctly requires a complete T12 landed-cost
    quote; its current brokerage contract intentionally rejects this legacy
    fixture.  Refund safety starts after payment, so seed the authoritative
    Order and line snapshot directly, while still exercising the strict T04
    Stripe Checkout adapter against the provider-shaped fixture.
    """
    _patch_stripe(monkeypatch)
    from thor.security.jwt_keys import verify
    from MAPstore.backend.platform_services.payment import instantiate_provider
    from MAPstore.backend.platform_services.shop_tax import compute_tax
    from MAPstore.services.shop_order.api import _quote_fee

    claims = verify(headers["Authorization"].split(" ", 1)[1])
    checkout = await instantiate_provider("stripe").create_checkout(
        order_no=f"SHOP-REFUND-{uuid4().hex[:8]}", currency="USD",
        items=[{"name": product.name, "unit_amount": product.price_cents,
                 "quantity": qty}],
        success_url="https://shop.example.test/store/orders")
    assert checkout.ok
    assert checkout.provider_ref == "cs_test_shop_round6"
    assert checkout.checkout_url == (
        "https://checkout.stripe.com/c/pay/cs_test_shop_round6")

    zone = await db_session.get(ShippingZone, product.zone_id)
    subtotal = int(product.price_cents) * qty
    shipping = _quote_fee(zone, qty, getattr(product, "weight_g", 0) or 0,
                           subtotal)
    tax_rule = await db_session.scalar(select(TaxRule).where(
        TaxRule.tenant_id == product.tenant_id,
        TaxRule.country == "US"))
    tax = compute_tax(tax_rule, subtotal, shipping)
    order = Order(
        tenant_id=claims["tid"], seller_tenant_id=product.tenant_id,
        user_id=claims["sub"], order_no=f"SHOP-REFUND-{uuid4().hex[:16]}",
        status=status, currency="USD", subtotal_cents=subtotal,
        shipping_fee_cents=shipping,
        total_cents=subtotal + shipping + tax.payable_cents,
        address=ADDR, payment_provider="stripe", payment_ref="pi_r6",
        stripe_session_id=checkout.provider_ref,
        checkout_url=checkout.checkout_url, waffo_order_id="pi_r6",
        tax_cents=tax.tax_cents, duty_cents=tax.duty_cents,
        tax_rate_bps=tax.rate_bps, incoterm=tax.incoterm)
    db_session.add(order)
    await db_session.flush()
    db_session.add(OrderItem(
        tenant_id=claims["tid"], order_id=order.id,
        product_id=product.id, product_name=product.name,
        unit_price_cents=product.price_cents, qty=qty,
        shipped_qty=qty if status == "shipped" else 0,
        tax_cents=0 if tax.tax_included_in_price else tax.tax_cents))
    await db_session.commit()
    return order


async def _ledger(db_session, tenant_id: str) -> dict:
    rows = (await db_session.execute(
        select(SellerLedgerEntry.entry_type,
               func.coalesce(func.sum(SellerLedgerEntry.amount_cents), 0))
        .where(SellerLedgerEntry.tenant_id == tenant_id)
        .group_by(SellerLedgerEntry.entry_type))).all()
    return {t: int(v or 0) for t, v in rows}


async def _accrue(db_session, order, product):
    from MAPstore.backend.platform_services.shop_settlement import accrue_order_paid
    # 卖家是**商品所属租户**，不是下单买家的租户；取错的话 _seller_shop 查不到
    # 店铺，accrue_order_paid 直接 skip，测试就成了空跑。
    order.seller_tenant_id = product.tenant_id
    result = await accrue_order_paid(db_session, order)
    await db_session.commit()
    return result


def _patch_refund(monkeypatch, refund_id="re_x", delay=False,
                  status="succeeded", full_amount_cents: int | None = None,
                  currency: str = "USD"):
    from MAPstore.backend.platform_services import stripe_shop

    calls = 0

    async def fake_refund(self, pi, reason="requested_by_customer",
                          amount_cents=0, **kwargs):
        nonlocal calls
        calls += 1
        if delay:
            await asyncio.sleep(0)      # 让出调度，制造交错
        # A terminal status is not enough for the Order ledger.  Fixtures
        # model Stripe's actual refund response: exact amount, currency, and
        # PaymentIntent are all provider-verified facts.
        amount = amount_cents or full_amount_cents
        payload = {"id": (refund_id if calls == 1 else f"{refund_id}_{calls}"),
                   "status": status}
        if amount is not None:
            payload.update({"amount": amount, "currency": currency,
                            "payment_intent": pi})
        return payload
    monkeypatch.setattr(stripe_shop.StripeShopClient, "create_refund",
                        fake_refund)


# ------------------------------------------------------ 折扣订单部分退
async def test_partial_refund_of_a_discounted_order_never_overpays(
        client, db_session, monkeypatch):
    """退款累计不得超过实付。

    这条从买家实付出发反过来卡死上限：不管中间的分摊怎么算、舍入怎么走，
    退出去的钱总额不能比收进来的多。是整条资金链路最后一道闸。
    """
    _, product = await _setup_shop(db_session)
    _, h = await _register(client, "b3d@x.com", "b3-d")
    order = await _paid_order(client, db_session, monkeypatch, h, product,
                              qty=3)
    _patch_refund(monkeypatch, "re_d")
    paid = order.total_cents
    r = await _refund_as_seller(db_session, order, paid - 1)
    assert r.status_code == 200, r.text
    # 再退 2 分就超过实付，必须被拒
    r = await _refund_as_seller(db_session, order, 2)
    assert r.status_code == 400, "累计退款超过实付却放行了"

    await db_session.refresh(order)
    assert order.refunded_cents <= paid


async def test_ambiguous_provider_refund_never_advances_local_money_state(
        client, db_session, monkeypatch):
    """An empty adapter response is not evidence that money was returned."""
    from MAPstore.backend.platform_services import stripe_shop

    _, product = await _setup_shop(db_session)
    _, headers = await _register(client, "b3-empty@x.com", "b3-empty")
    order = await _paid_order(client, db_session, monkeypatch, headers,
                              product, qty=1)

    async def ambiguous_refund(self, pi, reason="requested_by_customer",
                               amount_cents=0, **kwargs):
        return {}

    monkeypatch.setattr(stripe_shop.StripeShopClient, "create_refund",
                        ambiguous_refund)
    response = await _refund_as_seller(db_session, order, 1)
    assert response.status_code == 502
    await db_session.refresh(order)
    assert order.status == "paid"
    assert int(order.refunded_cents or 0) == 0


@pytest.mark.parametrize("provider_status", [
    "pending", "requires_action", "failed", "canceled",
])
async def test_unsettled_provider_refund_never_advances_local_money_state(
        client, db_session, monkeypatch, provider_status):
    """A Refund id is not evidence that Stripe actually returned the money."""
    from MAPstore.backend.platform_services import stripe_shop

    _, product = await _setup_shop(db_session)
    _, headers = await _register(
        client, f"b3-{provider_status}@x.com", f"b3-{provider_status}")
    order = await _paid_order(client, db_session, monkeypatch, headers,
                              product, qty=1)
    _patch_refund(monkeypatch, "re_unsettled", status=provider_status)

    async def current_refund(self, refund_id):
        assert refund_id == "re_unsettled"
        return {"id": refund_id, "status": provider_status}

    monkeypatch.setattr(stripe_shop.StripeShopClient, "get_refund",
                        current_refund)
    response = await _refund_as_seller(db_session, order, 1)
    assert response.status_code == 502
    await db_session.refresh(order)
    assert order.status == "paid"
    assert int(order.refunded_cents or 0) == 0


async def test_pending_provider_refund_converges_via_readback(
        client, db_session, monkeypatch):
    """Retry/readback may settle the same Refund id without issuing another."""
    from MAPstore.backend.platform_services import stripe_shop

    _, product = await _setup_shop(db_session)
    _, headers = await _register(client, "b3-converge@x.com", "b3-converge")
    order = await _paid_order(client, db_session, monkeypatch, headers,
                              product, qty=1)
    _patch_refund(monkeypatch, "re_converged", status="pending")

    async def current_refund(self, refund_id):
        return {"id": refund_id, "status": "succeeded", "amount": 1,
                "currency": order.currency, "payment_intent": "pi_r6"}

    monkeypatch.setattr(stripe_shop.StripeShopClient, "get_refund",
                        current_refund)
    response = await _refund_as_seller(db_session, order, 1)
    assert response.status_code == 200, response.text
    await db_session.refresh(order)
    assert order.status == "partially_refunded"
    assert int(order.refunded_cents or 0) == 1


async def test_terminal_refund_writes_only_verified_order_receipt(
        client, db_session, monkeypatch):
    """One successful money movement leaves a compact, immutable receipt."""
    _, product = await _setup_shop(db_session)
    _, headers = await _register(client, "receipt@x.com", "receipt")
    order = await _paid_order(client, db_session, monkeypatch, headers,
                              product, qty=1)
    _patch_refund(monkeypatch, "re_order_receipt")

    response = await _refund_as_seller(db_session, order, 1)
    assert response.status_code == 200, response.text

    receipt = await db_session.scalar(select(PaymentRefundReceipt).where(
        PaymentRefundReceipt.order_id == order.id))
    assert receipt is not None
    assert (receipt.provider, receipt.provider_refund_id, receipt.order_id,
            receipt.order_no, receipt.payment_ref, receipt.amount_cents,
            receipt.cumulative_refunded_cents, receipt.currency,
            receipt.status, receipt.source) == (
                "stripe", "re_order_receipt", order.id, order.order_no,
                "pi_r6", 1, 1, order.currency, "succeeded",
                "order_execution")
    assert receipt.idempotency_key.startswith("map-refund-")
    assert receipt.provider_verified_at is not None
    # The evidence ledger must never become a raw provider-payload archive.
    assert not {"raw", "payload", "customer", "address"}.intersection(
        PaymentRefundReceipt.__table__.columns.keys())


@pytest.mark.parametrize("field,value", [
    ("amount", 2),
    ("currency", "EUR"),
    ("payment_intent", "pi_other_payment"),
])
async def test_mismatched_provider_refund_facts_do_not_write_receipt_or_money(
        client, db_session, monkeypatch, field, value):
    """Provider success with contradictory facts is not a refund receipt."""
    from MAPstore.backend.platform_services import stripe_shop

    _, product = await _setup_shop(db_session)
    _, headers = await _register(
        client, f"receipt-mismatch-{field}@x.com", f"receipt-{field}")
    order = await _paid_order(client, db_session, monkeypatch, headers,
                              product, qty=1)

    async def mismatched_refund(self, pi, reason="requested_by_customer",
                                amount_cents=0, **kwargs):
        refund = {"id": f"re_mismatch_{field}", "status": "succeeded",
                  "amount": amount_cents, "currency": order.currency,
                  "payment_intent": pi}
        refund[field] = value
        return refund

    monkeypatch.setattr(stripe_shop.StripeShopClient, "create_refund",
                        mismatched_refund)
    response = await _refund_as_seller(db_session, order, 1)
    assert response.status_code == 502
    await db_session.refresh(order)
    assert int(order.refunded_cents or 0) == 0
    assert await db_session.scalar(select(PaymentRefundReceipt.id).where(
        PaymentRefundReceipt.order_id == order.id)) is None


async def test_incompatible_existing_refund_receipt_fails_closed(
        client, db_session, monkeypatch):
    """A provider refund id can never be silently reused for new money facts."""
    from MAPstore.backend.platform_services import stripe_shop

    _, product = await _setup_shop(db_session)
    _, headers = await _register(client, "receipt-collision@x.com",
                                 "receipt-collision")
    order = await _paid_order(client, db_session, monkeypatch, headers,
                              product, qty=1)
    db_session.add(PaymentRefundReceipt(
        tenant_id=order.tenant_id, provider="stripe",
        provider_refund_id="re_receipt_collision", order_id=order.id,
        order_no=order.order_no, payment_ref="pi_conflicting_order",
        amount_cents=1, cumulative_refunded_cents=1,
        currency=order.currency, idempotency_key="map-refund-conflict",
        status="succeeded", source="order_execution"))
    await db_session.commit()

    async def reused_refund(self, pi, reason="requested_by_customer",
                            amount_cents=0, **kwargs):
        return {"id": "re_receipt_collision", "status": "succeeded",
                "amount": amount_cents, "currency": order.currency,
                "payment_intent": pi}

    monkeypatch.setattr(stripe_shop.StripeShopClient, "create_refund",
                        reused_refund)
    response = await _refund_as_seller(db_session, order, 1)
    assert response.status_code == 409
    await db_session.refresh(order)
    assert int(order.refunded_cents or 0) == 0


async def test_refund_retry_reuses_provider_key_after_local_transaction_failure(
        client, db_session, monkeypatch):
    """A failed local settlement retry addresses one provider refund, not two."""
    from MAPstore.backend.platform_services import shop_settlement, stripe_shop
    from MAPstore.services.shop_order.refund_service import execute_order_refund

    _, product = await _setup_shop(db_session)
    _, headers = await _register(client, "receipt-retry@x.com", "receipt-retry")
    order = await _paid_order(client, db_session, monkeypatch, headers,
                              product, qty=1)
    order_id = order.id
    order_currency = order.currency
    calls = []

    async def provider_refund(self, pi, reason="requested_by_customer",
                              amount_cents=0, **kwargs):
        calls.append(kwargs["idempotency_key"])
        return {"id": "re_retry_same", "status": "succeeded",
                "amount": amount_cents, "currency": order_currency,
                "payment_intent": pi}

    real_accrue = shop_settlement.accrue_order_refund
    fail_once = True

    async def flaky_accrue(*args, **kwargs):
        nonlocal fail_once
        if fail_once:
            fail_once = False
            raise RuntimeError("settlement unavailable")
        return await real_accrue(*args, **kwargs)

    monkeypatch.setattr(stripe_shop.StripeShopClient, "create_refund",
                        provider_refund)
    monkeypatch.setattr(shop_settlement, "accrue_order_refund", flaky_accrue)
    with pytest.raises(RuntimeError, match="settlement unavailable"):
        await execute_order_refund(db_session, order, 1)
    await db_session.rollback()

    retry_order = await db_session.get(type(order), order_id)
    refund, _ = await execute_order_refund(db_session, retry_order, 1)
    await db_session.commit()
    assert refund["id"] == "re_retry_same"
    assert calls[0] == calls[1]
    receipts = (await db_session.scalars(select(PaymentRefundReceipt).where(
        PaymentRefundReceipt.order_id == order_id))).all()
    assert len(receipts) == 1
    assert receipts[0].idempotency_key == calls[0]


async def test_erp_refund_approval_executes_provider_refund_before_approval(
        client, db_session, monkeypatch):
    """The ERP approval RPC must not merely mark a request as approved.

    This is the exact route used by the ERP after-sale page.  It must invoke
    Order's provider-refund authority, persist the returned refund id, then
    and only then expose an approved request to the caller.
    """
    from MAPstore.backend.platform_services import shop_mail, stripe_shop
    from MAPstore.backend.domain.commerce_order_models import RefundRequest
    from MAPstore.services.shop_order.erp_internal_api import (
        RefundApprovalIn, approve_refund_request,
    )
    from MAPstore.runtime.internal_service_auth import InternalServiceContext

    _, product = await _setup_shop(db_session)
    _, buyer = await _register(client, "erp-refund@x.com", "erp-refund")
    order = await _paid_order(client, db_session, monkeypatch, buyer, product)
    request = await client.post(
        f"/v1/shop/orders/{order.id}/refund-request", headers=buyer,
        json={"reason": "test ERP approval"})
    assert request.status_code == 200, request.text
    request_id = request.json()["refund_request_id"]

    calls = []

    async def refund(self, payment_intent, reason="requested_by_customer",
                     amount_cents=0, **kwargs):
        calls.append((payment_intent, amount_cents, kwargs.get("idempotency_key")))
        return {"id": "re_erp_authority", "status": "succeeded",
                "amount": order.total_cents, "currency": order.currency,
                "payment_intent": payment_intent}

    async def no_mail(*args, **kwargs):
        return None

    monkeypatch.setattr(stripe_shop.StripeShopClient, "create_refund", refund)
    monkeypatch.setattr(shop_mail, "notify_refund_result", no_mail)
    result = await approve_refund_request(
        request_id, RefundApprovalIn(actor_id="erp-admin",
                                     decision_reason="买家符合退款政策",
                                     operation_key="refund-approval-r6"), product.tenant_id,
        db=db_session,
        internal=InternalServiceContext(
            service="shop-erp", tenant_id=product.tenant_id,
            operator_id="erp-admin", issued_at=0, nonce="direct-test-r6"))

    assert result["ok"] is True
    assert result["status"] == "approved"
    assert result["refund_id"] == "re_erp_authority"
    assert result["reviewed_by"] == "erp-admin"
    assert result["reviewed_at"]
    assert result["audit"] == {
        "decision": "approved",
        "actor_id": "erp-admin",
        "decided_at": result["reviewed_at"],
        "decision_reason": "买家符合退款政策",
        "operation_key": "refund-approval-r6",
    }
    assert calls and calls[0][0] == "pi_r6"
    assert calls[0][1] == 0 and calls[0][2].startswith("map-refund-")
    await db_session.refresh(order)
    request_row = await db_session.get(RefundRequest, request_id)
    assert request_row.status == "approved"
    assert request_row.refund_id == "re_erp_authority"
    assert request_row.reviewed_by == "erp-admin"
    assert order.status == "refunded"


async def test_erp_refund_approval_keeps_request_pending_when_provider_fails(
        client, db_session, monkeypatch):
    """A failed provider refund must not create a false ERP approval."""
    from fastapi import HTTPException
    from MAPstore.backend.platform_services import shop_mail, stripe_shop
    from MAPstore.backend.domain.commerce_order_models import RefundRequest
    from MAPstore.services.shop_order.erp_internal_api import (
        RefundApprovalIn, approve_refund_request,
    )
    from MAPstore.runtime.internal_service_auth import InternalServiceContext

    _, product = await _setup_shop(db_session)
    _, buyer = await _register(client, "erp-refund-fail@x.com", "erp-refund-fail")
    order = await _paid_order(client, db_session, monkeypatch, buyer, product)
    request = await client.post(
        f"/v1/shop/orders/{order.id}/refund-request", headers=buyer,
        json={"reason": "test failed ERP approval"})
    assert request.status_code == 200, request.text
    request_id = request.json()["refund_request_id"]

    async def failed_refund(self, *args, **kwargs):
        return {"id": "re_erp_failed", "status": "failed"}

    async def no_mail(*args, **kwargs):
        return None

    monkeypatch.setattr(stripe_shop.StripeShopClient, "create_refund", failed_refund)
    monkeypatch.setattr(shop_mail, "notify_refund_result", no_mail)
    with pytest.raises(HTTPException) as exc:
        await approve_refund_request(
            request_id, RefundApprovalIn(actor_id="erp-admin",
                                         decision_reason="支付已确认且应退款",
                                         operation_key="refund-approval-fail"), product.tenant_id,
            db=db_session,
            internal=InternalServiceContext(
                service="shop-erp", tenant_id=product.tenant_id,
                operator_id="erp-admin", issued_at=0,
                nonce="direct-test-fail"))
    assert exc.value.status_code == 502
    await db_session.refresh(order)
    request_row = await db_session.get(RefundRequest, request_id)
    assert request_row.status == "pending" and not request_row.refund_id
    assert order.status == "paid" and int(order.refunded_cents or 0) == 0


async def test_erp_audit_failure_returns_retryable_503_without_duplicate_refund(
        client, db_session, monkeypatch):
    """A real decision is committed once; an audit outage is retryable.

    The Order owner remains the authority for provider money movement and
    decision state.  The ERP request must expose a structured 503 when its
    audit commit fails, then a same-key retry must reuse the committed
    decision, create exactly one audit row, and never issue another refund.
    """
    from MAPstore.backend.domain.erp_models import ErpAuditEvent
    from MAPstore.backend.platform_services import shop_mail, stripe_shop
    from MAPstore.services.shop_erp import api as erp_api

    _, product = await _setup_shop(db_session)
    _, buyer = await _register(client, "erp-audit-retry@x.com", "erp-audit-retry")
    order = await _paid_order(client, db_session, monkeypatch, buyer, product)
    request = await client.post(
        f"/v1/shop/orders/{order.id}/refund-request", headers=buyer,
        json={"reason": "审计失败重试"})
    assert request.status_code == 200, request.text
    request_id = request.json()["refund_request_id"]

    calls = []

    async def refund(self, payment_intent, reason="requested_by_customer",
                     amount_cents=0, **kwargs):
        calls.append(kwargs.get("idempotency_key"))
        return {"id": "re_t14_audit_retry", "status": "succeeded",
                "amount": order.total_cents, "currency": order.currency,
                "payment_intent": payment_intent}

    async def no_mail(*args, **kwargs):
        return None

    monkeypatch.setattr(stripe_shop.StripeShopClient, "create_refund", refund)
    monkeypatch.setattr(shop_mail, "notify_refund_result", no_mail)

    endpoint = f"/v1/erp/shop/refund-requests/{request_id}/approve"
    payload = {"decision_reason": "审计失败后继续处理"}

    original_record_audit = erp_api.record_audit
    audit_attempts = 0

    def fail_once(*args, **kwargs):
        nonlocal audit_attempts
        audit_attempts += 1
        if audit_attempts == 1:
            raise RuntimeError("audit database unavailable")
        return original_record_audit(*args, **kwargs)

    monkeypatch.setattr(erp_api, "record_audit", fail_once)
    from MAPstore.runtime.auth import AuthContext
    from MAPstore.services.shop_erp.main import app as erp_app
    erp_app.dependency_overrides[erp_api._erp_admin] = lambda: AuthContext(
        user_id="erp-audit-operator", tenant_id=product.tenant_id,
        role="owner")
    try:
        first = await client.post(endpoint, json=payload)
        assert first.status_code == 503
        first_body = first.json()
        assert first_body["detail"] == "ERP audit persistence failed"
        assert first_body["error"] == {
            "code": "service_unavailable",
            "message": "ERP audit persistence failed",
            "request_id": first_body["request_id"],
        }

        from MAPstore.backend.domain.commerce_order_models import RefundRequest

        await db_session.refresh(order)
        request_row = await db_session.get(RefundRequest, request_id)
        assert request_row.status == "approved"
        assert request_row.refund_id == "re_t14_audit_retry"
        assert order.status == "refunded"
        assert len(calls) == 1
        assert await db_session.scalar(select(func.count()).select_from(
            ErpAuditEvent).where(
                ErpAuditEvent.tenant_id == product.tenant_id,
                ErpAuditEvent.action == "shop_refund.approved",
                ErpAuditEvent.entity_id == request_id)) == 0

        second = await client.post(endpoint, json=payload)
        assert second.status_code == 200, second.text
        assert second.json()["status"] == "approved"
        assert len(calls) == 1
        audit_rows = (await db_session.scalars(select(ErpAuditEvent).where(
            ErpAuditEvent.tenant_id == product.tenant_id,
            ErpAuditEvent.action == "shop_refund.approved",
            ErpAuditEvent.entity_id == request_id))).all()
        assert len(audit_rows) == 1
        assert audit_rows[0].metadata_json["operation_key"] == (
            f"erp:refund:{request_id}:approved")
        assert audit_rows[0].metadata_json["decision_reason"] == payload[
            "decision_reason"]

        third = await client.post(endpoint, json=payload)
        assert third.status_code == 200, third.text
        assert len((await db_session.scalars(select(ErpAuditEvent).where(
            ErpAuditEvent.tenant_id == product.tenant_id,
            ErpAuditEvent.action == "shop_refund.approved",
            ErpAuditEvent.entity_id == request_id))).all()) == 1
    finally:
        erp_app.dependency_overrides.pop(erp_api._erp_admin, None)


async def test_line_allocation_closes_with_the_order_totals(
        client, db_session, monkeypatch):
    """行级分摊之和必须与订单级金额闭合——这是按行退款的地基。

    地基一旦有偏差，后面每一笔按行退款都会带着同样的偏差，且方向一致（不是
    正负抵消），累积起来就是系统性的多退或少退。
    """
    _, product = await _setup_shop(db_session)
    _, h = await _register(client, "b3c@x.com", "b3-c")
    order = await _paid_order(client, db_session, monkeypatch, h, product,
                              qty=3)

    lines = (await db_session.scalars(select(OrderItem).where(
        OrderItem.order_id == order.id))).all()
    assert sum(i.discount_cents for i in lines) == order.discount_cents
    assert sum(i.tax_cents for i in lines) <= (order.tax_cents or 0)
    gross = sum(i.unit_price_cents * i.qty for i in lines)
    assert gross == order.subtotal_cents, "行级毛额与订单小计对不上"


# ------------------------------------------------------ 含税订单部分退
async def test_inclusive_tax_order_reverses_the_full_goods_base(
        client, db_session, monkeypatch):
    """含税订单整单退：商家销售额必须冲平，不能只冲回不含税的那部分。

    这是 B0-4 那条资损线的回归位：total_cents 含税、结算基数不含，按
    「退款额 / total_cents」的比例冲回会让 19% VAT 的订单只冲回约 84%，
    剩下那截永久变成商家可提现余额。
    """
    _, product = await _setup_shop(db_session)
    db_session.add(TaxRule(tenant_id=product.tenant_id, country="US",
                           rate_bps=1900, incoterm="DDP", kind="vat"))
    await _as_seller_shop(db_session, product)
    _, h = await _register(client, "b3t@x.com", "b3-t")
    order = await _paid_order(client, db_session, monkeypatch, h, product,
                              qty=2)
    accrued = await _accrue(db_session, order, product)
    assert "skipped" not in accrued, f"分账没计提：{accrued}"
    _patch_refund(monkeypatch, "re_t", full_amount_cents=order.total_cents,
                  currency=order.currency)
    r = await _refund_as_seller(db_session, order)
    assert r.status_code == 200, r.text

    book = await _ledger(db_session, product.tenant_id)
    # 销售额入账与冲回必须相抵；抽成同理
    assert book.get(SALE, 0) + book.get(REFUND, 0) == 0, (
        f"商品净额没冲平，账上还挂着虚假销售额：{book}")
    assert book.get(COMMISSION, 0) + book.get(COMMISSION_REFUND, 0) == 0, (
        f"抽成没冲平：{book}")


# ------------------------------------------- B3-6 含税报价不得重复退税
# 口径见 docs/phase2/decisions/refund-tax.md（B-TAX1）不变量 2。
# 这三条守的是同一件事：**买家拿回的钱不能多于他为这批货付出的钱**。断言一律
# 从「买家实付」出发，不从分摊函数的返回值出发——后者正是要被检验的东西。

async def _order_with_tax(client, db_session, monkeypatch, *, email,
                          inclusive: bool, qty=2):
    """下一单带税的、已发货的订单（已发货才谈得上退货）。"""
    _, product = await _setup_shop(db_session)
    db_session.add(TaxRule(tenant_id=product.tenant_id, country="US",
                           rate_bps=1900, incoterm="DDP", kind="vat",
                           price_includes_tax=inclusive))
    await db_session.commit()
    _, h = await _register(client, email, email.split("@")[0])
    order = await _paid_order(client, db_session, monkeypatch, h, product,
                              qty=qty, status="shipped")
    line = await db_session.scalar(select(OrderItem).where(
        OrderItem.order_id == order.id))
    # 税规没被取到的话，下面所有断言都会在「税额恒 0」上恒真——测试全绿却什么
    # 也没守住。这一句把空跑挡在门外。
    assert order.tax_cents > 0, "税规没生效，本用例成了空跑"
    return order, line, h


async def _rma_refund_cents(client, headers, order, line, qty) -> int:
    """走真链路建退货单，返回它算出的退款额。"""
    r = await client.post(f"/v1/shop/orders/{order.id}/returns",
                          headers=headers,
                          json={"reason": "尺寸不合适",
                                "items": [{"order_item_id": line.id,
                                           "qty": qty}]})
    assert r.status_code == 200, r.text
    return int(r.json()["refund_amount_cents"])


async def test_inclusive_price_return_does_not_refund_the_vat_twice(
        client, db_session, monkeypatch):
    """含税报价退 1 件：退款额 = 单价，一分不多。

    含税报价下单价**本身含 VAT**。若行级还摊着一份税，退款额就成了「含税单价
    + 再来一笔税」——实测多退约 15.97%（19% 税率）。这条是那个缺陷的直译。
    """
    order, line, h = await _order_with_tax(client, db_session, monkeypatch,
                                           email="b36i@x.com", inclusive=True)
    assert line.tax_cents == 0, "含税报价的行级税额必须是 0（税已在单价里）"

    got = await _rma_refund_cents(client, h, order, line, qty=1)
    assert got == line.unit_price_cents, (
        f"退 1 件应恰好退回含税单价 {line.unit_price_cents}，实际 {got}")


async def test_inclusive_price_full_return_excludes_the_shipping_fee(
        client, db_session, monkeypatch):
    """含税报价退整行：退款额 = 商品净额，运费不退。

    这条单列是因为 ``min(..., total_cents)`` 会把「多退税」悄悄换成「多退运费」
    ——退整单时退款额恰好被顶到订单总额，看着合理，实则连运费一起退了。
    cap 不是保护，它只是把一种错换成另一种错。
    """
    order, line, h = await _order_with_tax(client, db_session, monkeypatch,
                                           email="b36f@x.com", inclusive=True)
    assert order.shipping_fee_cents > 0, "运费为 0 的话这条测试什么也没测"

    got = await _rma_refund_cents(client, h, order, line, qty=line.qty)
    assert got == order.subtotal_cents
    assert got == order.total_cents - order.shipping_fee_cents, (
        f"退整行把运费也退了：{got} vs 应为 "
        f"{order.total_cents - order.shipping_fee_cents}")


async def test_exclusive_price_return_still_refunds_the_tax(
        client, db_session, monkeypatch):
    """不含税报价：行为逐分不变——税照退，运费与运费那份税照旧不退。

    B3-6 只该动含税报价这一支。这条钉住另一支没被顺手改坏：买家在货款之外
    另付了税，货退了那笔税就该跟着回去（B-TAX1 不变量 1）。
    """
    order, line, h = await _order_with_tax(client, db_session, monkeypatch,
                                           email="b36e@x.com", inclusive=False)
    assert line.tax_cents > 0, "不含税报价的行级税额不该是 0，否则税退不出去"

    got = await _rma_refund_cents(client, h, order, line, qty=line.qty)
    assert got == line.unit_price_cents * line.qty + line.tax_cents
    assert got < order.total_cents, "运费与运费那份税不该退"


# --------------------------------------------- B3-7 退税必须留下可冲减的记录
# 退给买家的税要能在申报时冲掉，否则平台按原始销项缴、这笔税就是净损失。
# 这一组守的是「钱退了，账上有据」——只测记录本身，不测申报。

async def _refund_all(db_session, order):
    r = await _refund_as_seller(db_session, order)
    assert r.status_code == 200, r.text


async def test_refunded_tax_is_recorded_for_exclusive_orders(
        client, db_session, monkeypatch):
    """价外税整单退：应冲减的销项税 = 订单代收的全部税额。"""
    order, _line, _h = await _order_with_tax(client, db_session, monkeypatch,
                                             email="b37e@x.com",
                                             inclusive=False)
    _patch_refund(monkeypatch, "re_t7e",
                  full_amount_cents=order.total_cents,
                  currency=order.currency)
    await _refund_all(db_session, order)

    await db_session.refresh(order)
    assert order.refunded_tax_cents == order.tax_cents > 0, (
        "整单退却没把代收的税记成应冲减，申报时这笔税冲不掉")


async def test_refunded_tax_is_recorded_for_inclusive_orders(
        client, db_session, monkeypatch):
    """价内税整单退：税在价里，也必须记——否则 EU 订单的冲减全部丢失。

    这一支最容易被漏：`refunded_cents` 里看不出税，行级税额又是 0（B3-6），
    不从含税额里倒推就等于认定「EU 退货不产生任何销项冲减」。
    """
    order, _line, _h = await _order_with_tax(client, db_session, monkeypatch,
                                             email="b37i@x.com",
                                             inclusive=True)
    _patch_refund(monkeypatch, "re_t7i",
                  full_amount_cents=order.total_cents,
                  currency=order.currency)
    await _refund_all(db_session, order)

    await db_session.refresh(order)
    assert order.refunded_tax_cents == order.tax_cents > 0, (
        "价内税退款没记冲减额，EU 订单的销项税将永远冲不掉")


async def test_ddu_refund_records_no_creditable_tax(
        client, db_session, monkeypatch):
    """DDU：税由承运商向买家收，平台没代收也没申报，无税可冲。

    这条挡的是反向的错——凭空冲减一笔从没缴过的税，比漏冲更麻烦。
    """
    _, product = await _setup_shop(db_session)
    db_session.add(TaxRule(tenant_id=product.tenant_id, country="US",
                           rate_bps=1900, incoterm="DDU", kind="vat"))
    await db_session.commit()
    _, h = await _register(client, "b37d@x.com", "b37d")
    order = await _paid_order(client, db_session, monkeypatch, h, product,
                              qty=2)
    assert order.tax_cents > 0, "DDU 也该记录预估税额，否则本用例是空跑"
    _patch_refund(monkeypatch, "re_t7d",
                  full_amount_cents=order.total_cents,
                  currency=order.currency)
    await _refund_all(db_session, order)

    await db_session.refresh(order)
    assert order.refunded_tax_cents == 0, "DDU 凭空冲减了一笔没代收的税"


async def test_repeated_partial_refunds_never_over_credit_the_tax(
        client, db_session, monkeypatch):
    """多次部分退：逐笔舍入累加不得超过订单代收的税额。

    与 B3-5 那条「冲回不得超过计提基数」同构——冲减额一旦超过实际缴纳额，
    就是向税务机关多要钱，性质比漏冲严重得多。
    """
    order, _line, _h = await _order_with_tax(client, db_session, monkeypatch,
                                             email="b37m@x.com",
                                             inclusive=False)
    _patch_refund(monkeypatch, "re_t7m")
    slice_cents = max(1, order.total_cents // 7)
    for _ in range(6):
        r = await _refund_as_seller(db_session, order, slice_cents)
        assert r.status_code == 200, r.text

    await db_session.refresh(order)
    assert 0 < order.refunded_tax_cents <= order.tax_cents, (
        f"冲减额 {order.refunded_tax_cents} 超过了代收税额 {order.tax_cents}")


def test_ledger_flags_refunds_that_left_no_tax_record():
    """台账把「代收了税、退了款、却没有退税记录」的订单单列出来。

    混进汇总的话，「应冲减」被低估却看不出原因——而低估的方向恰恰是平台
    多缴税。存量单（0086 之前）必然落在这一类，不能被静默吞掉。
    """
    from MAPstore.scripts.refund_tax_ledger import missing_tax_record, summarize

    rows = [
        {"country": "DE", "currency": "EUR", "incoterm": "DDP",
         "refunded": 1000, "creditable_tax": 160, "tax_collected": 160,
         "duty_unrefunded": 0},
        {"country": "DE", "currency": "EUR", "incoterm": "DDP",
         "refunded": 500, "creditable_tax": 0, "tax_collected": 80,
         "duty_unrefunded": 20},          # 存量单：退了款没记税
        {"country": "US", "currency": "EUR", "incoterm": "DDU",
         "refunded": 300, "creditable_tax": 0, "tax_collected": 50,
         "duty_unrefunded": 0},           # DDU 本就没有记录，不算异常
    ]
    assert summarize(rows)["DE"] == {"orders": 2, "refunded": 1500,
                                     "tax": 160, "duty": 20,
                                     "currency": "EUR"}
    flagged = missing_tax_record(rows)
    assert len(flagged) == 1 and flagged[0]["refunded"] == 500


# ------------------------------------------------------ 多次部分退
async def test_repeated_partial_refunds_never_exceed_the_base(
        client, db_session, monkeypatch):
    """多次部分退：逐笔舍入不得累积出超额冲回。

    每笔各自舍入、各自冲回，偏差会同向累积。冲回总额一旦超过原计提基数，
    商家余额就变成负数——那是凭空从商家账上多扣的钱。
    """
    _, product = await _setup_shop(db_session)
    await _as_seller_shop(db_session, product, rate_bps=333)
    _, h = await _register(client, "b3m@x.com", "b3-m")
    order = await _paid_order(client, db_session, monkeypatch, h, product,
                              qty=3)
    accrued = await _accrue(db_session, order, product)
    # 不断言这一句，accrue_order_paid 一旦静默 skip，下面所有台账断言都会因为
    # 「台账全空」而恒真——测试永远绿，却什么也没守住。
    assert "skipped" not in accrued, f"分账没计提，本用例成了空跑：{accrued}"
    _patch_refund(monkeypatch, "re_m")
    slice_cents = max(1, order.total_cents // 7)
    for _ in range(6):
        r = await _refund_as_seller(db_session, order, slice_cents)
        assert r.status_code == 200, r.text

    book = await _ledger(db_session, product.tenant_id)
    # 冲回额（负号）不得超过入账额
    assert -book.get(REFUND, 0) <= book.get(SALE, 0), (
        f"冲回超过了原计提基数：{book}")
    assert book.get(COMMISSION_REFUND, 0) <= -book.get(COMMISSION, 0), (
        f"抽成返还超过了原计提抽成：{book}")
    await db_session.refresh(order)
    assert order.refunded_cents <= order.total_cents


# ------------------------------------------------------ 并发部分退
async def test_concurrent_partial_refunds_do_not_double_spend(
        client, db_session, monkeypatch):
    """并发两笔部分退：合计不得超过实付。

    并发是这条链路最薄弱的地方——两个请求各自读到同一个 refunded_cents，
    各自认为余额够退，于是退出去的钱超过买家实付。这条测试是那个场景的直译。
    """
    _, product = await _setup_shop(db_session)
    _, h = await _register(client, "b3p@x.com", "b3-p")
    order = await _paid_order(client, db_session, monkeypatch, h, product,
                              qty=2)
    _patch_refund(monkeypatch, "re_p", delay=True)
    half = order.total_cents // 2 + 10          # 两笔相加超过实付
    results = await asyncio.gather(
        _refund_as_seller(db_session, order, half),
        _refund_as_seller(db_session, order, half),
        return_exceptions=True)
    ok = [r for r in results
          if not isinstance(r, Exception) and r.status_code == 200]
    assert ok, f"两笔都失败了，不是并发保护的预期形态：{results}"

    await db_session.refresh(order)
    assert order.refunded_cents <= order.total_cents, (
        f"并发退款超过实付：refunded={order.refunded_cents} "
        f"total={order.total_cents}")
