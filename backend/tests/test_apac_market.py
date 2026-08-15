"""批次 E · E1-E4 亚太市场服务验收。"""
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from app.domain.e1_notifications import (
    NotificationMessage, NotificationPreference, NotificationProvider)
from app.domain.e2_customers import (
    CustomerPointsLedger, CustomerProfile, CustomerStoreCredit,
    CustomerSubscription)
from app.domain.e3_b2b import B2bPriceTier, B2bQuoteRequest
from app.domain.e4_apac import ApacCarrierRoute, ApacTaxRule, PaymentMethod
from services.shop_erp import apac_market as apac

pytestmark = pytest.mark.asyncio

TENANT = "tenant-e"


async def test_notification_preferences_and_idempotent_enqueue(db_session):
    await apac.register_provider(
        db_session, tenant_id=TENANT, code="line-main", channel="line",
        enabled=True)
    await apac.set_preference(
        db_session, tenant_id=TENANT, user_id="u1", channel="line",
        enabled=True)
    rows = await apac.enqueue_notification(
        db_session, tenant_id=TENANT, user_id="u1", subject="Hi",
        body="Hello", idempotency_key="ntf-1")
    assert len(rows) == 1
    rows2 = await apac.enqueue_notification(
        db_session, tenant_id=TENANT, user_id="u1", subject="Hi",
        body="Hello", idempotency_key="ntf-1")
    assert len(rows2) == 1


async def test_points_and_store_credit_ledgers(db_session):
    profile = await apac.adjust_points(
        db_session, tenant_id=TENANT, contact_id="c1", delta=10,
        idempotency_key="pts-1")
    assert profile.points_balance == 10
    await apac.adjust_store_credit(
        db_session, tenant_id=TENANT, contact_id="c1", amount_cents=500,
        idempotency_key="credit-1")
    assert profile.store_credit_cents == 500
    with pytest.raises(ValueError, match="insufficient store credit"):
        await apac.adjust_store_credit(
            db_session, tenant_id=TENANT, contact_id="c1", amount_cents=-600,
            idempotency_key="credit-2")


async def test_subscription_transition(db_session):
    sub = await apac.create_subscription(
        db_session, tenant_id=TENANT, contact_id="c1", product_id="p1",
        interval="month")
    assert sub.status == "active"
    await apac.transition_subscription(db_session, subscription_id=sub.id,
                                       action="pause")
    assert sub.status == "paused"
    with pytest.raises(ValueError, match="invalid subscription transition"):
        await apac.transition_subscription(db_session, subscription_id=sub.id,
                                           action="expire")


async def test_b2b_quote_moq_and_approval(db_session):
    await apac.upsert_price_tier(
        db_session, tenant_id=TENANT, product_id="p1", min_qty=10,
        unit_price_cents=900)
    quote = await apac.create_quote(
        db_session, tenant_id=TENANT, contact_id="c1",
        lines=[{"product_id": "p1", "qty": 10}], moq=10)
    assert quote.total_cents == 9000
    with pytest.raises(ValueError, match="below MOQ"):
        await apac.create_quote(
            db_session, tenant_id=TENANT, contact_id="c1",
            lines=[{"product_id": "p1", "qty": 5}], moq=10)
    await apac.submit_quote(db_session, quote_id=quote.id)
    await apac.approve_quote(db_session, quote_id=quote.id, approved_by="op")
    assert quote.status == "approved"


async def test_apac_payment_tax_carrier(db_session):
    await apac.register_payment_method(
        db_session, tenant_id=TENANT, code="paynow", countries=["SG"],
        currencies=["SGD"])
    methods = await apac.list_payment_methods(
        db_session, tenant_id=TENANT, country="SG")
    assert [m.code for m in methods] == ["paynow"]

    await apac.upsert_apac_tax_rule(
        db_session, tenant_id=TENANT, country="SG", regime="sg_gst",
        rate_bps=900)
    rate = await apac.effective_tax_rate(
        db_session, tenant_id=TENANT, country="SG", amount_cents=10000)
    assert rate == 900

    await apac.upsert_carrier_route(
        db_session, tenant_id=TENANT, country="SG", carrier_code="ninja",
        service_level="standard", cod_supported=True)
    routes = await apac.route_carrier(
        db_session, tenant_id=TENANT, country="SG", cod=True)
    assert [r.carrier_code for r in routes] == ["ninja"]
