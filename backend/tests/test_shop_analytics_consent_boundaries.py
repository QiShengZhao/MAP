"""Fail-closed consent boundaries through the real application test client."""
from http.cookies import SimpleCookie

import pytest
from sqlalchemy import func, select

from thor_platform.config import settings
from MAPstore.backend.domain.commerce_order_models import (
    AnalyticsEvent, ShopAnalyticsConsentReceipt,
)
from MAPstore.services.shop_order.api import ANALYTICS_CONSENT_COOKIE


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", [None, "null", "https://evil.example",
    "https://shop.example.evil", "https://shop.example/path",
    "https://shop.example?source=trusted"])
async def test_untrusted_consent_write_does_not_create_receipt(
        client, db_session, monkeypatch, origin):
    monkeypatch.setattr(settings, "CORS_ORIGINS", ["https://shop.example"])
    before = await db_session.scalar(select(func.count()).select_from(
        ShopAnalyticsConsentReceipt))
    headers = {"X-Forwarded-Host": "shop.example", "X-Forwarded-Proto": "https"}
    if origin is not None:
        headers["Origin"] = origin
    response = await client.post("/v1/shop/analytics-consent", headers=headers,
                                 json={"consent": "granted"})
    assert response.status_code == 403
    assert "set-cookie" not in response.headers
    assert await db_session.scalar(select(func.count()).select_from(
        ShopAnalyticsConsentReceipt)) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("token", ["short", "x" * 43, "x" * 129])
async def test_unknown_credentials_do_not_authorize_legacy_events(
        client, db_session, token):
    headers = {"Cookie": f"{ANALYTICS_CONSENT_COOKIE}={token}"}
    response = await client.get("/v1/shop/analytics-consent", headers=headers)
    assert response.status_code == 200
    assert response.json()["consent"] == "unknown"
    before = await db_session.scalar(select(func.count()).select_from(AnalyticsEvent))
    for claim in ({}, {"consent": "granted"}, {"consent": "not_required"}):
        tracked = await client.post("/v1/shop/track", headers=headers, json={
            "event": "product_view", "session_id": "untrusted-session", **claim,
        })
        assert tracked.status_code == 204
    assert await db_session.scalar(select(func.count()).select_from(AnalyticsEvent)) == before


@pytest.mark.asyncio
async def test_explicit_denial_sets_secure_httponly_cookie_without_analytics(
        client, db_session, monkeypatch):
    origin = str(client.base_url).rstrip("/")
    monkeypatch.setattr(settings, "CORS_ORIGINS", [origin])
    monkeypatch.setattr(settings, "SECURE_COOKIES", True)
    before = await db_session.scalar(select(func.count()).select_from(AnalyticsEvent))
    response = await client.post("/v1/shop/analytics-consent",
        headers={"Origin": origin}, json={"consent": "denied"})
    assert response.status_code == 200
    assert response.json() == {"consent": "denied", "policy_version": "shop-analytics-v1"}
    cookies = SimpleCookie()
    cookies.load(response.headers["set-cookie"])
    cookie = cookies[ANALYTICS_CONSENT_COOKIE]
    assert cookie["secure"] and cookie["httponly"]
    assert cookie["samesite"].lower() == "strict"
    assert cookie["path"] == "/"
    assert await db_session.scalar(select(func.count()).select_from(AnalyticsEvent)) == before
