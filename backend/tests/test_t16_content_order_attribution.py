"""T16 content-to-order attribution stays signed, consented and seller-safe."""
from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from thor_platform.config import settings
from thor.domain.models import PLATFORM_TENANT_SLUG, Tenant
from thor.platform.infra import service_client
from MAPstore.backend.domain.commerce_order_models import AnalyticsEvent, Order
from MAPstore.services.shop_order import api as shop_api
from MAPstore.services.content_attribution import issue_content_attribution_token


async def _platform(db_session):
    row = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    if row is None:
        row = Tenant(name="Platform", slug=PLATFORM_TENANT_SLUG, plan="enterprise")
        db_session.add(row)
        await db_session.commit()
    return row


def _token(monkeypatch, *, seller="seller-a", product="product-a", variant="sku-a"):
    secret = "t16-content-secret-32-bytes"
    monkeypatch.setattr(settings, "JWT_SECRET", secret)
    return issue_content_attribution_token(
        content_tenant_id="platform-content", post_id="post-a",
        merchant_tenant_id=seller, product_id=product, variant_id=variant,
        secret=secret)


@pytest.mark.asyncio
async def test_content_source_is_catalog_signed_and_bound_to_exact_seller_sku(
        client, db_session, monkeypatch):
    platform = await _platform(db_session)
    origin = str(client.base_url).rstrip("/")
    monkeypatch.setattr(settings, "CORS_ORIGINS", [*settings.CORS_ORIGINS, origin])
    products = {"product-a": SimpleNamespace(tenant_id="seller-a", active=True)}

    async def products_brief(ids, db=None):
        return {key: products[key] for key in ids if key in products}

    async def variants_brief(ids, db=None):
        return {"product-a": [SimpleNamespace(id="sku-a", active=True)]}

    async def seller_shop(tenant_id, db=None):
        return {"exists": True, "tenant_id": tenant_id, "status": "active"}

    async def platform_id(_db):
        return platform.id

    monkeypatch.setattr(shop_api.catalog_client, "products_brief", products_brief)
    monkeypatch.setattr(shop_api.catalog_client, "variants_brief", variants_brief)
    monkeypatch.setattr(shop_api.platform_client, "seller_shop_by_tenant", seller_shop)
    monkeypatch.setattr(service_client.platform_client, "platform_tenant_id", platform_id)
    assert (await client.post("/v1/shop/analytics-consent",
                              headers={"Origin": origin},
                              json={"consent": "granted"})).status_code == 200

    token = _token(monkeypatch)
    body = {"event": "add_to_cart", "product_id": "product-a",
            "variant_id": "sku-a", "content_source_token": token,
            "session_id": "t16-session-a", "idempotency_key": "t16-add-a"}
    assert (await client.post("/v1/shop/track", json=body)).status_code == 204
    row = await db_session.scalar(select(AnalyticsEvent).where(
        AnalyticsEvent.idempotency_key == "t16-add-a"))
    assert row.seller_tenant_id == "seller-a"
    assert row.meta["content_source_id"] == "journal:platform-content:post-a"
    assert "content_source_token" not in row.meta

    assert (await client.post("/v1/shop/track", json={
        **body, "idempotency_key": "t16-forged-seller", "content_source_token": token[:-1] + "x",
    })).status_code == 204
    assert (await client.post("/v1/shop/track", json={
        **body, "idempotency_key": "t16-forged-sku", "variant_id": "sku-other",
    })).status_code == 204
    await db_session.rollback()
    forged_seller = await db_session.scalar(select(AnalyticsEvent).where(
        AnalyticsEvent.idempotency_key == "t16-forged-seller"))
    forged_sku = await db_session.scalar(select(AnalyticsEvent).where(
        AnalyticsEvent.idempotency_key == "t16-forged-sku"))
    assert forged_seller is not None and "content_source_id" not in forged_seller.meta
    assert forged_sku is not None and "content_source_id" not in forged_sku.meta

    assert (await client.post("/v1/shop/analytics-consent",
                              headers={"Origin": origin},
                              json={"consent": "denied"})).status_code == 200
    assert (await client.post("/v1/shop/track", json={
        **body, "idempotency_key": "t16-after-revoke"})).status_code == 204
    await db_session.rollback()
    assert await db_session.scalar(select(AnalyticsEvent).where(
        AnalyticsEvent.idempotency_key == "t16-after-revoke")) is None


@pytest.mark.asyncio
async def test_server_paid_conversion_is_idempotent_and_money_is_not_event_input(
        db_session, monkeypatch):
    platform = await _platform(db_session)
    async def platform_id(_db):
        return platform.id

    monkeypatch.setattr(service_client.platform_client, "platform_tenant_id",
                        platform_id)
    order = Order(
        tenant_id="buyer-a", seller_tenant_id="seller-a", user_id="buyer-a",
        order_no="T16-PAID-A", status="paid", currency="USD", total_cents=2400,
        paid_at=datetime.utcnow(), marketing_session_id="t16-session-paid",
        marketing_content_source_id="journal:platform-content:post-a",
        payment_ref="provider-paid-a")
    db_session.add(order)
    await db_session.commit()
    order_id = order.id
    await shop_api._record_authoritative_conversion(db_session, order)
    await shop_api._record_authoritative_conversion(db_session, order)
    await db_session.rollback()
    rows = (await db_session.scalars(select(AnalyticsEvent).where(
        AnalyticsEvent.event == "payment_success"))).all()
    assert len(rows) == 1
    assert rows[0].seller_tenant_id == "seller-a"
    assert rows[0].meta == {
        "order_id": order_id, "order_no": "T16-PAID-A", "currency": "USD",
        "source": "server_payment", "content_source_id": "journal:platform-content:post-a",
    }
    assert rows[0].idempotency_key == f"shopfront:payment_success:{order_id}"
    assert "revenue_cents" not in rows[0].meta
