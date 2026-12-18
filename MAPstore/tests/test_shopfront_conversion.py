"""Shopfront conversion rates use consented Order rows and never export identities."""

from datetime import datetime, timedelta, timezone
import json
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from MAPstore.backend.domain.commerce_order_models import (
    AnalyticsEvent, Order, PaymentRefundReceipt, ShopAnalyticsConsentReceipt, ShopFunnelEvent,
    ShopSearchQuery, ShopSession,
)
from MAPstore.scripts import shopfront_conversion as report


START = datetime(2026, 5, 1)
END = START + timedelta(days=1)
TENANT = "private-platform-tenant"
PRODUCT = "private-item"
SESSION = "private-session"


@pytest.fixture
async def order(tmp_path, monkeypatch):
    url = "sqlite+aiosqlite:///" + str(tmp_path / "order.db")
    monkeypatch.setenv("ORDER_DATABASE_URL", url)
    monkeypatch.setenv("COMMERCE_PLATFORM_TENANT_ID", TENANT)
    monkeypatch.setenv("ENV", "test")
    engine = create_async_engine(url)
    try:
        async with engine.begin() as db:
            for model in (AnalyticsEvent, ShopAnalyticsConsentReceipt, ShopFunnelEvent, ShopSession,
                          Order, PaymentRefundReceipt, ShopSearchQuery):
                await db.run_sync(model.__table__.create)
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


def event(name, minute, *, session=SESSION, device="desktop", product=PRODUCT, **changes):
    attributed = name in {"product_view", "add_to_cart", "begin_checkout"}
    row = dict(
        source="shopfront", consent="granted", env="test", tenant_id=TENANT,
        session_id=session, event=name, occurred_at=START + timedelta(minutes=minute),
        source_version="shopfront:merchant-consent-v2" if attributed else "shopfront:consent-v1",
        seller_tenant_id=TENANT if attributed else None, event_version=2 if attributed else 1,
        context={"device": device, "placement": "platform"},
        path="/store/product/private-slug" if name in {"product_view", "add_to_cart"} else "/store/cart",
        meta={"product_id": product, "query": "private-keyword"},
    )
    return AnalyticsEvent(**{**row, **changes})


async def test_only_the_latest_exposure_per_session_device_and_product_converts(order):
    async with order() as db:
        db.add_all([
            event("search", 0), event("search", 1), event("search", 1),
            event("search_click", 3), event("search_click", 2),
            event("search", 4), event("search_click", 5, session="other-session"),
            event("search_click", 6, device="mobile"), event("search_click", 35),
            event("search", 40, device="mobile"), event("search_click", 40, device="mobile"),
            event("product_view", 0), event("add_to_cart", 1, product="different"),
            event("product_view", 2), event("add_to_cart", 3, path="/store/search"),
            event("product_view", 5), event("add_to_cart", 35), event("add_to_cart", 36),
            event("add_to_cart", 3, device="tablet"), event("product_view", 4, device="tablet"),
            event("page_view", 0), event("page_view", 2, path="/cart"),
            event("begin_checkout", 3), event("begin_checkout", 4),
            event("page_view", 5, path="/store/shop"),
            event("page_view", 2, device="mobile", path="/store/shop", meta={"placement": "cart_drawer"}),
            event("begin_checkout", 4, device="mobile"),
        ])
        await db.commit()
    data = await report.collect(START.replace(tzinfo=timezone.utc), END.replace(tzinfo=timezone.utc))
    assert data["since"] == "2026-05-01T00:00:00Z"
    desktop = data["by_device"]["desktop"]
    assert desktop["search_to_product_click"] == {"denominator": 3, "conversions": 1, "rate": 0.333333}
    assert desktop["product_view_to_add_to_cart"] == desktop["search_to_product_click"]
    assert desktop["cart_to_checkout"] == {"denominator": 2, "conversions": 1, "rate": 0.5}
    mobile = data["by_device"]["mobile"]
    assert mobile["search_to_product_click"] == {"denominator": 1, "conversions": 0, "rate": 0}
    assert mobile["cart_to_checkout"] == {"denominator": 1, "conversions": 1, "rate": 1}
    assert mobile["product_view_to_add_to_cart"] == {"denominator": 0, "conversions": 0, "rate": None}
    assert data["by_device"]["tablet"]["product_view_to_add_to_cart"]["rate"] == 0
    assert "private-" not in json.dumps(data)


async def test_rejects_unconsented_unscoped_legacy_and_out_of_window_signals(order):
    async with order() as db:
        db.add_all([
            event("search", -1), event("search", 1440), event("search", 1, consent="denied"),
            event("search", 2, consent="unknown"), event("search", 3, env="sim"),
            event("search", 4, source="erp"), event("search", 5, tenant_id="other"),
            event("search", 6, source_version="legacy:v1"), event("search", 7, session=" "),
            event("search", 8, device="private-unknown"), event("search", 9, context={"device": "mobile"}),
            event("search", 10, context={"device": "mobile", "placement": "foreign"}),
            event("product_view", 11, seller_tenant_id="other"),
            event("product_view", 12, seller_tenant_id=None),
            event("product_view", 13, product=""), event("product_view", 14, event_version=1),
            event("page_view", 15, path="/store/cart-preview"),
        ])
        await db.commit()
    data = await report.collect(START, END)
    assert set(data["by_device"]) == {"mobile", "desktop", "tablet"}
    assert all(metric == {"denominator": 0, "conversions": 0, "rate": None}
               for group in data["by_device"].values() for metric in group.values())


async def test_uses_real_order_event_envelopes_and_ignores_replays(order, monkeypatch):
    from MAPstore.services.shop_order import api, erp_internal_api

    monkeypatch.setattr(api, "rate_limit", AsyncMock())
    monkeypatch.setattr(api, "platform_tenant_id", AsyncMock(return_value=TENANT))
    monkeypatch.setattr(api.settings, "ENV", "production")
    monkeypatch.setenv("ENV", "production")
    monkeypatch.setattr(api.platform_client, "platform_tenant_id", AsyncMock(return_value=TENANT))
    monkeypatch.setattr(api.catalog_client, "products_brief", AsyncMock(return_value={
        PRODUCT: SimpleNamespace(tenant_id=TENANT, active=True)}))
    monkeypatch.setattr(api.platform_client, "seller_shop_by_tenant", AsyncMock(return_value={
        "exists": True, "tenant_id": TENANT, "status": "active", "store_slug": "platform"}))
    cookie = "opaque-consent-cookie" * 2
    async with order() as db:
        db.add(ShopAnalyticsConsentReceipt(token_hash=api._analytics_consent_hash(cookie), status="granted"))
        await db.commit()

    async def get_db():
        async with order() as db:
            yield db

    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[api.get_db] = get_db
    before = datetime.now(timezone.utc).replace(tzinfo=None)
    base = {"session_id": SESSION, "consent": "granted",
            "context": {"device": "mobile", "placement": "platform"}}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://shop") as client:
        path = "/v1/shop/track"
        assert (await client.post(path, json={**base, "event": "search"})).status_code == 204
        client.cookies.set(api.ANALYTICS_CONSENT_COOKIE, cookie)
        for name, extra in [
            ("search", {"meta": {"results_count": 3}}),
            ("search_click", {"product_id": PRODUCT}),
            ("product_view", {"path": "/store/product/mug", "product_id": PRODUCT}),
            ("add_to_cart", {"path": "/store/product/mug", "product_id": PRODUCT}),
            ("page_view", {"path": "/store/shop", "meta": {"placement": "cart_drawer"}}),
            ("begin_checkout", {"product_ids": [PRODUCT]}),
        ]:
            payload = {**base, **extra, "event": name, "idempotency_key": "private-key-" + name}
            for _ in range(2):
                assert (await client.post(path, json=payload)).status_code == 204
    after = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(seconds=1)
    async with order() as db:
        rows = (await db.scalars(select(AnalyticsEvent))).all()
        assert len(rows) == 6
        assert {row.env for row in rows} == {"prod"}
        assert all("query" not in row.meta for row in rows)
        assert await db.scalar(select(ShopSearchQuery.id)) is None
        funnel = await erp_internal_api.merchant_funnel(
            tenant_id=TENANT, days=1, market="", since=before.isoformat(), until=after.isoformat(), db=db)
        assert [row["count"] for row in funnel["stages"][:3]] == [1, 1, 1]
    data = await report.collect(before, after)
    assert data["environment"] == "prod"
    assert all(metric == {"denominator": 1, "conversions": 1, "rate": 1}
               for metric in data["by_device"]["mobile"].values())
    assert "private-" not in json.dumps(data)


async def test_production_alias_applies_to_existing_search_records(order, monkeypatch):
    from MAPstore.core.config import settings
    from MAPstore.services.shop_order.search_queries import record_search

    monkeypatch.setattr(settings, "ENV", "production")
    async with order() as db:
        await record_search(db, tenant_id=TENANT, session_id=SESSION, meta={"query": "private-keyword"})
        await db.commit()
        assert await db.scalar(select(ShopSearchQuery.env)) == "prod"


async def test_cli_produces_only_aggregates_and_cannot_modify_order_snapshot(order, tmp_path, monkeypatch):
    async with order() as db:
        db.add_all([event("search", 1), event("search_click", 61)])
        await db.commit()
    snapshot = tmp_path / "order.db"
    original = snapshot.read_bytes()
    cmd = [sys.executable, "-m", "MAPstore.scripts.shopfront_conversion",
           "--since", "2026-05-01T02:00:00+02:00", "--until", "2026-05-01T01:00:00Z"]
    result = subprocess.run(cmd, capture_output=True, text=True, check=True)
    assert snapshot.read_bytes() == original
    assert "private-" not in result.stdout + result.stderr
    data = json.loads(result.stdout)
    assert data["since"] == "2026-05-01T00:00:00Z"
    assert data["until_exclusive"] == "2026-05-01T01:00:00Z"
    assert data["by_device"]["desktop"]["search_to_product_click"]["denominator"] == 1
    assert data["by_device"]["desktop"]["search_to_product_click"]["rate"] == 0
    missing = tmp_path / "private-missing.db"
    monkeypatch.setenv("ORDER_DATABASE_URL", "sqlite+aiosqlite:///" + str(missing))
    failed = subprocess.run(cmd, capture_output=True, text=True)
    assert failed.returncode != 0 and failed.stdout == "" and "private-" not in failed.stderr
    assert not missing.exists()
    monkeypatch.delenv("ORDER_DATABASE_URL")
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///" + str(snapshot))
    assert subprocess.run(cmd, capture_output=True).returncode != 0
