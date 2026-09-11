"""Merchant funnel facts stay seller-scoped and money-authoritative."""
from datetime import datetime, timedelta

import httpx
import pytest

from thor_platform.config import settings
from thor.domain.models import PLATFORM_TENANT_SLUG, Tenant
from thor.platform.infra import service_client
from MAPstore.backend.domain.commerce_order_models import (
    AnalyticsEvent, Order, PaymentRefundReceipt, ShopSession,
)
from MAPstore.services.shop_erp.order_client import ErpOrderClient
from MAPstore.services.shop_order.erp_internal_api import merchant_funnel


@pytest.mark.asyncio
async def test_merchant_funnel_uses_order_facts_and_never_leaks_platform_events(
        db_session, monkeypatch):
    platform = Tenant(name="Platform", slug=PLATFORM_TENANT_SLUG,
                      plan="enterprise")
    db_session.add(platform)
    await db_session.flush()
    now = datetime.utcnow()
    paid = Order(tenant_id="buyer-a", seller_tenant_id="seller-a",
                 user_id="buyer-a", order_no="SHOP-FUNNEL-A", status="paid",
                 total_cents=1250, currency="USD", checkout_url="https://pay/a",
                 marketing_session_id="session-a", paid_at=now - timedelta(hours=1))
    other = Order(tenant_id="buyer-b", seller_tenant_id="seller-b",
                  user_id="buyer-b", order_no="SHOP-FUNNEL-B", status="paid",
                  total_cents=9900, currency="EUR", checkout_url="https://pay/b",
                  marketing_session_id="session-b", paid_at=now - timedelta(hours=1))
    db_session.add_all([paid, other])
    await db_session.flush()
    db_session.add_all([
        ShopSession(tenant_id=platform.id, session_id="session-a",
                    last_utm_source="newsletter"),
        ShopSession(tenant_id=platform.id, session_id="session-b",
                    last_utm_source=""),
        AnalyticsEvent(tenant_id=platform.id, source="shopfront",
                       event="product_view", session_id="session-b"),
        PaymentRefundReceipt(
            tenant_id="seller-a", provider="stripe", provider_refund_id="re_funnel_a",
            order_id=paid.id, order_no=paid.order_no, payment_ref="pi_funnel_a",
            amount_cents=250, cumulative_refunded_cents=250, currency="USD",
            idempotency_key="refund-funnel-a"),
    ])
    await db_session.commit()

    async def platform_id(_db):
        return platform.id

    monkeypatch.setattr(service_client.platform_client, "platform_tenant_id", platform_id)
    body = await merchant_funnel("seller-a", days=7, db=db_session)

    assert body["tenant_id"] == "seller-a"
    assert body["window"]["timezone"] == "UTC"
    assert body["window"]["end_exclusive"] is True
    stages = {row["key"]: row for row in body["stages"]}
    assert stages["product_view"]["status"] == "available"
    assert stages["product_view"]["count"] == 0
    assert stages["add_to_cart"]["count"] == 0
    assert stages["begin_checkout"]["count"] == 0
    assert stages["begin_checkout"]["status"] == "available"
    assert stages["payment_redirect"]["count"] == 0
    assert stages["payment_redirect"]["status"] == "available"
    assert stages["order_created"]["count"] == 1
    assert stages["payment_session_created"]["count"] == 1
    assert stages["paid"]["count"] == 1
    assert body["money"]["gmv_by_currency"] == [
        {"currency": "USD", "count": 1, "amount_cents": 1250}]
    assert body["money"]["refunds_by_currency"] == [
        {"currency": "USD", "count": 1, "amount_cents": 250}]
    assert body["attribution"]["paid_orders_by_source"] == [
        {"source": "newsletter", "count": 1}]


@pytest.mark.asyncio
async def test_merchant_funnel_client_keeps_seller_scope_and_window(monkeypatch):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"stages": []})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        service_client.httpx, "AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs))
    monkeypatch.setattr(settings, "ORDER_SERVICE_URL", "http://order-svc")

    assert await ErpOrderClient().merchant_funnel("seller-a", days=30) == {"stages": []}
    assert seen["url"] == (
        "http://order-svc/internal/orders/analytics/merchant-funnel?tenant_id=seller-a&days=30")
