"""Verified product browser events are seller-scoped without client claims."""
from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from thor_platform.config import settings
from thor.domain.models import PLATFORM_TENANT_SLUG, Tenant
from thor.platform.infra import service_client
from MAPstore.backend.domain.commerce_order_models import AnalyticsEvent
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
async def test_catalog_verified_product_events_are_seller_scoped_and_counted(
        client, db_session, monkeypatch):
    platform = await _platform(db_session)
    origin = str(client.base_url).rstrip("/")
    monkeypatch.setattr(settings, "CORS_ORIGINS", [*settings.CORS_ORIGINS, origin])

    products = {
        "product-a": SimpleNamespace(tenant_id="seller-a", active=True),
        "product-b": SimpleNamespace(tenant_id="seller-b", active=True),
        "product-inactive": SimpleNamespace(tenant_id="seller-a", active=False),
        "product-closed-shop": SimpleNamespace(tenant_id="seller-closed", active=True),
    }

    async def products_brief(ids, db=None):
        return {product_id: products[product_id] for product_id in ids
                if product_id in products}

    async def seller_shop(tenant_id, db=None):
        return {"exists": tenant_id != "seller-closed", "tenant_id": tenant_id,
                "status": "active" if tenant_id != "seller-closed" else "suspended"}

    async def platform_id(_db):
        return platform.id

    monkeypatch.setattr(shop_api.catalog_client, "products_brief", products_brief)
    monkeypatch.setattr(shop_api.platform_client, "seller_shop_by_tenant", seller_shop)
    monkeypatch.setattr(service_client.platform_client, "platform_tenant_id", platform_id)

    granted = await client.post("/v1/shop/analytics-consent",
                                headers={"Origin": origin}, json={"consent": "granted"})
    assert granted.status_code == 200

    product_a = {"event": "product_view", "product_id": "product-a",
                 "session_id": "session-a", "idempotency_key": "view-a-1",
                 "meta": {"seller": "seller-b", "seller_tenant_id": "seller-b",
                          "merchant_tenant_id": "seller-b"}}
    assert (await client.post("/v1/shop/track", json=product_a)).status_code == 204
    assert (await client.post("/v1/shop/track", json=product_a)).status_code == 204
    assert (await client.post("/v1/shop/track", json={
        **product_a, "product_id": "product-b"})).status_code == 409
    assert (await client.post("/v1/shop/track", json={
        "event": "add_to_cart", "product_id": "product-a", "session_id": "session-a",
        "idempotency_key": "cart-a-1"})).status_code == 204
    assert (await client.post("/v1/shop/track", json={
        "event": "product_view", "product_id": "product-b", "session_id": "session-b",
        "idempotency_key": "view-b-1", "meta": {"seller": "seller-a"}})).status_code == 204

    for product_id, key in (("missing", "missing-1"), ("product-inactive", "inactive-1"),
                            ("product-closed-shop", "closed-1")):
        assert (await client.post("/v1/shop/track", json={
            "event": "product_view", "product_id": product_id,
            "idempotency_key": key})).status_code == 204

    async def unavailable_catalog(ids, db=None):
        raise HTTPException(503, "catalog unavailable")

    monkeypatch.setattr(shop_api.catalog_client, "products_brief", unavailable_catalog)
    assert (await client.post("/v1/shop/track", json={
        "event": "product_view", "product_id": "product-a",
        "idempotency_key": "catalog-down-1"})).status_code == 503
    monkeypatch.setattr(shop_api.catalog_client, "products_brief", products_brief)

    await db_session.rollback()
    rows = (await db_session.scalars(select(AnalyticsEvent).where(
        AnalyticsEvent.source == "shopfront").order_by(AnalyticsEvent.idempotency_key))).all()
    by_key = {row.idempotency_key: row for row in rows}
    assert set(by_key) == {"cart-a-1", "view-a-1", "view-b-1"}
    assert by_key["view-a-1"].seller_tenant_id == "seller-a"
    assert by_key["view-b-1"].seller_tenant_id == "seller-b"
    assert by_key["view-a-1"].source_version == shop_api.MERCHANT_ATTRIBUTED_EVENT_VERSION
    assert by_key["view-a-1"].event_version == 2
    assert not {"seller", "seller_tenant_id", "merchant_tenant_id"} & set(
        by_key["view-a-1"].meta)

    db_session.add(AnalyticsEvent(
        tenant_id=platform.id, source="shopfront", event="product_view",
        seller_tenant_id=None, env=getattr(settings, "ENV", "prod"),
        consent="granted", source_version="shopfront:consent-v1",
        occurred_at=datetime.utcnow(), idempotency_key="legacy-unattributed"))
    await db_session.commit()

    seller_a = await merchant_funnel("seller-a", days=7, db=db_session)
    seller_b = await merchant_funnel("seller-b", days=7, db=db_session)
    stages_a = {stage["key"]: stage for stage in seller_a["stages"]}
    stages_b = {stage["key"]: stage for stage in seller_b["stages"]}
    assert stages_a["product_view"]["count"] == 1
    assert stages_a["add_to_cart"]["count"] == 1
    assert stages_b["product_view"]["count"] == 1
    assert stages_b["add_to_cart"]["count"] == 0
    assert stages_a["product_view"]["metric"] == "events"
    assert seller_a["money"]["gmv_by_currency"] == []
    assert seller_a["money"]["refunds_by_currency"] == []
