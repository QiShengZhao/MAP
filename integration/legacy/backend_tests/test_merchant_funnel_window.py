"""Boundary and provenance checks against actual isolated Order models."""
from datetime import datetime, timedelta, timezone

import pytest

from thor.domain.models import PLATFORM_TENANT_SLUG, Tenant
from thor.platform.infra import service_client
from MAPstore.backend.domain.commerce_order_models import AnalyticsEvent, Order, PaymentRefundReceipt
from MAPstore.services.shop_order import erp_internal_api


@pytest.mark.asyncio
@pytest.mark.parametrize("days", [1, 7, 30, 90])
async def test_funnel_half_open_window_currency_and_authority(db_session, monkeypatch, days):
    end = datetime(2026, 9, 10, 12)
    start = end - timedelta(days=days)

    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return end.replace(tzinfo=timezone.utc) if tz else end

    monkeypatch.setattr(erp_internal_api, "datetime", FrozenDatetime)
    platform = Tenant(name="Platform", slug=PLATFORM_TENANT_SLUG, plan="enterprise")
    db_session.add(platform)
    await db_session.flush()

    async def platform_id(_db):
        return platform.id

    monkeypatch.setattr(service_client.platform_client, "platform_tenant_id", platform_id)

    def order(key, at, amount, currency="USD", **extra):
        fields = dict(tenant_id="buyer-a", seller_tenant_id="seller-a", user_id="buyer-a",
                      order_no=f"WINDOW-{days}-{key}", status="paid", currency=currency,
                      total_cents=amount, paid_at=at, created_at=start + timedelta(hours=1))
        fields.update(extra)
        return Order(**fields)

    first = order("start", start, 1000)
    euro = order("euro", end - timedelta(hours=1), 2000, "EUR")
    before = order("before", start - timedelta(microseconds=1), 9000)
    db_session.add_all([
        first, euro, before,
        order("end", end, 8000),
        order("test", start, 7000, is_test=True),
        order("foreign", start, 6000, tenant_id="seller-a", seller_tenant_id="seller-b"),
        order("missing-paid-time", None, 5000),
        AnalyticsEvent(tenant_id=platform.id, source="shopfront", event="payment_success",
                       session_id="untrusted", meta={"amount_cents": 999999999, "merchant_tenant_id": "seller-a"}),
    ])
    await db_session.flush()

    def refund(key, target, at, amount):
        return PaymentRefundReceipt(
            tenant_id="seller-a", provider="stripe", provider_refund_id=f"re_window_{days}_{key}",
            order_id=target.id, order_no=target.order_no, payment_ref=f"pi_window_{key}",
            amount_cents=amount, cumulative_refunded_cents=amount, currency=target.currency,
            idempotency_key=f"window-{days}-{key}", provider_verified_at=at,
        )

    db_session.add_all([
        refund("start", before, start, 100),
        refund("euro", euro, end - timedelta(hours=1), 200),
        refund("end", first, end, 300),
        refund("before", first, start - timedelta(microseconds=1), 400),
    ])
    await db_session.commit()

    result = await erp_internal_api.merchant_funnel("seller-a", days=days, db=db_session)
    repeat = await erp_internal_api.merchant_funnel("seller-a", days=days, db=db_session)
    assert result["money"] == repeat["money"]
    assert result["money"]["gmv_by_currency"] == [
        {"currency": "EUR", "count": 1, "amount_cents": 2000},
        {"currency": "USD", "count": 1, "amount_cents": 1000},
    ]
    assert result["money"]["refunds_by_currency"] == [
        {"currency": "EUR", "count": 1, "amount_cents": 200},
        {"currency": "USD", "count": 1, "amount_cents": 100},
    ]
    assert result["attribution"]["paid_orders_by_source"] == [{"source": "unknown", "count": 2}]
    assert result["window"]["end_exclusive"] is True
    stages = {stage["key"]: stage for stage in result["stages"]}
    assert stages["paid"]["count"] == 2
    assert stages["product_view"]["count"] == 0
