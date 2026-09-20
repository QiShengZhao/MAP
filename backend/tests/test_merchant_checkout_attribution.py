"""Order-authoritative browser checkout stages stay merchant-safe."""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from thor_platform.config import settings
from thor.domain.models import PLATFORM_TENANT_SLUG, Tenant
from thor.platform.infra import service_client
from MAPstore.backend.domain.commerce_order_models import AnalyticsEvent, Order
from MAPstore.services.shop_order import api as shop_api
from MAPstore.services.shop_order.erp_internal_api import merchant_funnel


async def _platform(db_session):
    platform = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    if platform is None:
        platform = Tenant(name="Platform", slug=PLATFORM_TENANT_SLUG,
                          plan="enterprise")
        db_session.add(platform)
        await db_session.commit()
    return platform


@pytest.mark.asyncio
async def test_checkout_products_and_order_redirect_proof_are_merchant_scoped(
        client, db_session, monkeypatch):
    platform = await _platform(db_session)
    origin = str(client.base_url).rstrip("/")
    monkeypatch.setattr(settings, "CORS_ORIGINS", [*settings.CORS_ORIGINS, origin])
    products = {
        "a-1": SimpleNamespace(tenant_id="seller-a", active=True),
        "a-2": SimpleNamespace(tenant_id="seller-a", active=True),
        "b-1": SimpleNamespace(tenant_id="seller-b", active=True),
        "inactive": SimpleNamespace(tenant_id="seller-a", active=False),
    }

    async def products_brief(ids, db=None):
        return {product_id: products[product_id] for product_id in ids
                if product_id in products}

    async def variants_brief(ids, db=None):
        return {"a-1": [
            SimpleNamespace(id="variant-a-1", active=True),
            SimpleNamespace(id="variant-a-2", active=True),
        ]} if "a-1" in ids else {}

    async def seller_shop(tenant_id, db=None):
        return {"exists": True, "tenant_id": tenant_id, "status": "active"}

    async def platform_id(_db):
        return platform.id

    monkeypatch.setattr(shop_api.catalog_client, "products_brief", products_brief)
    monkeypatch.setattr(shop_api.catalog_client, "variants_brief", variants_brief)
    monkeypatch.setattr(shop_api.platform_client, "seller_shop_by_tenant", seller_shop)
    monkeypatch.setattr(service_client.platform_client, "platform_tenant_id", platform_id)
    assert (await client.post("/v1/shop/analytics-consent", headers={"Origin": origin},
                              json={"consent": "granted"})).status_code == 200

    begin = {"event": "begin_checkout", "product_ids": ["a-1"],
             "idempotency_key": "checkout-begin-a", "meta": {"seller": "seller-b"}}
    assert (await client.post("/v1/shop/track", json=begin)).status_code == 204
    assert (await client.post("/v1/shop/track", json=begin)).status_code == 204
    assert (await client.post("/v1/shop/track", json={
        **begin, "product_ids": ["a-1", "a-2"]})).status_code == 409
    variant_begin = {
        "event": "begin_checkout", "product_ids": ["a-1"],
        "checkout_items": [{"product_id": "a-1", "variant_id": "variant-a-1"}],
        "idempotency_key": "checkout-variant-a"}
    assert (await client.post("/v1/shop/track", json=variant_begin)).status_code == 204
    assert (await client.post("/v1/shop/track", json=variant_begin)).status_code == 204
    assert (await client.post("/v1/shop/track", json={
        **variant_begin, "checkout_items": [
            {"product_id": "a-1", "variant_id": "variant-a-2"}]})).status_code == 409
    for product_ids, key in (([], "checkout-empty"), (["a-1", "b-1"], "checkout-mixed"),
                             (["a-1", "inactive"], "checkout-inactive"),
                             (["a-1", "missing"], "checkout-missing")):
        assert (await client.post("/v1/shop/track", json={
            "event": "begin_checkout", "product_ids": product_ids,
            "idempotency_key": key})).status_code == 204

    order_a = Order(tenant_id="buyer-a", seller_tenant_id="seller-a", user_id="buyer-a",
                    order_no="SHOP-REDIRECT-A", checkout_url="https://pay.example/a",
                    checkout_idempotency_key="order-attempt-a")
    order_b = Order(tenant_id="buyer-b", seller_tenant_id="seller-b", user_id="buyer-b",
                    order_no="SHOP-REDIRECT-B", checkout_url="https://pay.example/b",
                    checkout_idempotency_key="order-attempt-b")
    db_session.add_all([order_a, order_b])
    await db_session.commit()
    response_a = shop_api._checkout_response(order_a)
    response_b = shop_api._checkout_response(order_b)
    assert response_a["order_id"] == order_a.id
    assert response_a["analytics_redirect_token"]
    assert response_a["analytics_redirect_idempotency_key"]

    redirect = {"event": "payment_redirect", "order_id": response_a["order_id"],
                "analytics_redirect_token": response_a["analytics_redirect_token"],
                "idempotency_key": response_a["analytics_redirect_idempotency_key"]}
    assert (await client.post("/v1/shop/track", json=redirect)).status_code == 204
    assert (await client.post("/v1/shop/track", json=redirect)).status_code == 204
    assert (await client.post("/v1/shop/track", json={
        **redirect, "order_id": response_b["order_id"]})).status_code == 204
    assert (await client.post("/v1/shop/track", json={
        **redirect, "idempotency_key": "redirect-forged-key",
        "analytics_redirect_token": response_a["analytics_redirect_token"][:-1] + "x"})).status_code == 204

    original_time = shop_api.time.time
    now = original_time()
    monkeypatch.setattr(shop_api.time, "time", lambda: now)
    expired_token, expired_key = shop_api._analytics_redirect_proof(order_b)
    monkeypatch.setattr(shop_api.time, "time", lambda: now + shop_api.ANALYTICS_REDIRECT_TTL_SECONDS + 1)
    assert (await client.post("/v1/shop/track", json={
        "event": "payment_redirect", "order_id": order_b.id,
        "analytics_redirect_token": expired_token, "idempotency_key": expired_key})).status_code == 204
    monkeypatch.setattr(shop_api.time, "time", original_time)

    assert (await client.post("/v1/shop/analytics-consent", headers={"Origin": origin},
                              json={"consent": "denied"})).status_code == 200
    assert (await client.post("/v1/shop/track", json={
        "event": "payment_redirect", "order_id": order_b.id,
        "analytics_redirect_token": response_b["analytics_redirect_token"],
        "idempotency_key": response_b["analytics_redirect_idempotency_key"]})).status_code == 204

    await db_session.rollback()
    rows = (await db_session.scalars(select(AnalyticsEvent).where(
        AnalyticsEvent.source == "shopfront").order_by(AnalyticsEvent.idempotency_key))).all()
    by_key = {row.idempotency_key: row for row in rows}
    assert set(by_key) == {"checkout-begin-a", "checkout-variant-a",
                           response_a["analytics_redirect_idempotency_key"]}
    assert by_key["checkout-begin-a"].seller_tenant_id == "seller-a"
    assert by_key[response_a["analytics_redirect_idempotency_key"]].seller_tenant_id == "seller-a"
    assert by_key[response_a["analytics_redirect_idempotency_key"]].source_version == shop_api.MERCHANT_ATTRIBUTED_EVENT_VERSION
    assert "analytics_redirect_token" not in by_key[response_a["analytics_redirect_idempotency_key"]].meta

    seller_a = await merchant_funnel("seller-a", days=7, db=db_session)
    stages = {stage["key"]: stage for stage in seller_a["stages"]}
    assert stages["begin_checkout"]["count"] == 2
    assert stages["payment_redirect"]["count"] == 1
    assert stages["payment_redirect"]["status"] == "available"
    assert seller_a["money"]["gmv_by_currency"] == []
    assert seller_a["money"]["refunds_by_currency"] == []

    async def unavailable_catalog(ids, db=None):
        raise HTTPException(503, "catalog unavailable")

    monkeypatch.setattr(shop_api.catalog_client, "products_brief", unavailable_catalog)
    assert (await client.post("/v1/shop/analytics-consent", headers={"Origin": origin},
                              json={"consent": "granted"})).status_code == 200
    assert (await client.post("/v1/shop/track", json={
        "event": "begin_checkout", "product_ids": ["a-1"],
        "idempotency_key": "checkout-catalog-down"})).status_code == 503
