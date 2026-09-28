"""统一埋点 analytics_events：买家双写 + ERP 商家上报 + 看板聚合。"""
import pytest
from sqlalchemy import select

from thor.domain.models import Tenant, PLATFORM_TENANT_SLUG
from MAPstore.backend.domain.commerce_order_models import AnalyticsEvent


async def _ensure_platform(db_session):
    pt = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    if not pt:
        pt = Tenant(name="平台自营", slug=PLATFORM_TENANT_SLUG,
                    plan="enterprise")
        db_session.add(pt)
        await db_session.commit()
    return pt


async def _register(client, email: str, tenant: str):
    reg = (await client.post("/v1/auth/register", json={
        "email": email, "password": "Str0ng!Passw0rd",
        "tenant_name": tenant})).json()
    tok = (await client.post("/v1/auth/login", json={
        "email": email, "password": "Str0ng!Passw0rd"})).json()["access_token"]
    return reg, {"Authorization": f"Bearer {tok}"}


@pytest.mark.asyncio
async def test_shop_track_writes_unified_event(client, db_session):
    await _ensure_platform(db_session)
    r = await client.post("/v1/shop/track", json={
        "event": "search", "session_id": "s-search",
        "path": "/store/search", "meta": {"query": "茶杯"}})
    assert r.status_code == 204, r.text
    row = await db_session.scalar(select(AnalyticsEvent).where(
        AnalyticsEvent.session_id == "s-search"))
    assert row is not None
    assert row.source == "shopfront"
    assert row.event == "search"
    assert row.meta["query"] == "茶杯"


@pytest.mark.asyncio
async def test_shop_track_funnel_also_writes_analytics(client, db_session):
    await _ensure_platform(db_session)
    r = await client.post("/v1/shop/track", json={
        "event": "product_view", "session_id": "s-funnel",
        "product_id": "p1", "path": "/store/product/p1"})
    assert r.status_code == 204, r.text
    row = await db_session.scalar(select(AnalyticsEvent).where(
        AnalyticsEvent.session_id == "s-funnel"))
    assert row is not None
    assert row.event == "product_view"


@pytest.mark.asyncio
async def test_erp_analytics_track_requires_auth_and_writes(client, db_session):
    anon = await client.post("/v1/erp/analytics/track",
                             json={"event": "page_view"})
    assert anon.status_code == 401

    reg, h = await _register(client, "erp-ana@x.com", "erp-ana")
    r = await client.post("/v1/erp/analytics/track", headers=h, json={
        "event": "ship", "session_id": "s-erp",
        "path": "/fulfillment", "meta": {"order_id": "o1"}})
    assert r.status_code == 204, r.text
    row = await db_session.scalar(select(AnalyticsEvent).where(
        AnalyticsEvent.session_id == "s-erp"))
    assert row is not None
    assert row.source == "erp"
    assert row.tenant_id == reg["tenant_id"]
    assert row.actor


@pytest.mark.asyncio
async def test_erp_analytics_overview_aggregates_both_sources(client, db_session):
    await _ensure_platform(db_session)
    _, h = await _register(client, "erp-overview@x.com", "erp-overview")

    for _ in range(3):
        await client.post("/v1/shop/track", json={
            "event": "page_view", "session_id": "b-pv", "path": "/store/"})
    await client.post("/v1/shop/track", json={
        "event": "search", "session_id": "b-search",
        "path": "/store/search", "meta": {"query": "杯"}})
    await client.post("/v1/shop/track", json={
        "event": "product_view", "session_id": "b-prod",
        "product_id": "p1", "path": "/store/product/p1"})

    for _ in range(2):
        await client.post("/v1/erp/analytics/track", headers=h, json={
            "event": "page_view", "session_id": "e-pv", "path": "/products"})
    await client.post("/v1/erp/analytics/track", headers=h, json={
        "event": "ship", "session_id": "e-ship", "path": "/fulfillment"})

    r = await client.get("/v1/erp/analytics/overview?days=7", headers=h)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["erp"]["page_views"] == 2
    assert d["erp"]["events"]["ship"] == 1
    assert d["buyer"]["page_views"] == 3
    assert d["buyer"]["searches"] == 1
    assert d["buyer"]["funnel"]["product_view"] == 1
    assert any(t["query"] == "杯" for t in d["buyer"]["top_searches"])
    assert any(t["product_id"] == "p1" for t in d["buyer"]["top_products"])
