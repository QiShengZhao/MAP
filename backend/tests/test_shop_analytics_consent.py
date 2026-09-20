"""Order-owned analytics consent is the sole authority for /v1/shop/track."""
from http.cookies import SimpleCookie
from hashlib import sha256

import pytest
from sqlalchemy import select

from thor_platform.config import settings
from thor.domain.models import PLATFORM_TENANT_SLUG, Tenant
from MAPstore.backend.domain.commerce_order_models import (
    AnalyticsEvent, ShopAnalyticsConsentReceipt,
)
from MAPstore.services.shop_order.api import ANALYTICS_CONSENT_COOKIE


async def _ensure_platform(db_session):
    platform = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    if platform is None:
        platform = Tenant(name="Platform", slug=PLATFORM_TENANT_SLUG,
                          plan="enterprise")
        db_session.add(platform)
        await db_session.commit()
    return platform


def _cookie_token(response) -> str:
    parsed = SimpleCookie()
    parsed.load(response.headers["set-cookie"])
    return parsed[ANALYTICS_CONSENT_COOKIE].value


@pytest.mark.asyncio
async def test_analytics_consent_receipt_gates_track_and_rotates_on_withdrawal(
        client, db_session, monkeypatch):
    await _ensure_platform(db_session)
    origin = str(client.base_url).rstrip("/")
    monkeypatch.setattr(settings, "CORS_ORIGINS", [*settings.CORS_ORIGINS, origin])
    event = {"event": "page_view", "session_id": "consent-session",
             "idempotency_key": "consent-event-1",
             "consent": "granted"}

    unknown = await client.get("/v1/shop/analytics-consent")
    assert unknown.status_code == 200
    assert unknown.json() == {"consent": "unknown", "policy_version": "shop-analytics-v1"}
    blocked = await client.post("/v1/shop/track", json=event)
    assert blocked.status_code == 204
    assert await db_session.scalar(select(AnalyticsEvent).where(
        AnalyticsEvent.idempotency_key == "consent-event-1")) is None

    rejected = await client.post("/v1/shop/analytics-consent",
                                 headers={"Origin": "https://evil.example"},
                                 json={"consent": "granted"})
    assert rejected.status_code == 403

    granted = await client.post("/v1/shop/analytics-consent",
                                headers={"Origin": origin}, json={"consent": "granted"})
    assert granted.status_code == 200
    assert granted.json() == {"consent": "granted", "policy_version": "shop-analytics-v1"}
    token_before_withdrawal = _cookie_token(granted)
    token_before_withdrawal_hash = sha256(
        token_before_withdrawal.encode("utf-8")).hexdigest()
    assert "httponly" in granted.headers["set-cookie"].lower()
    assert "samesite=strict" in granted.headers["set-cookie"].lower()

    stored = await client.post("/v1/shop/track", json=event)
    assert stored.status_code == 204
    row = await db_session.scalar(select(AnalyticsEvent).where(
        AnalyticsEvent.idempotency_key == "consent-event-1"))
    assert row is not None
    assert row.consent == "granted"
    assert row.source_version == "shopfront:consent-v1"

    denied = await client.post("/v1/shop/analytics-consent",
                               headers={"Origin": origin}, json={"consent": "denied"})
    assert denied.json() == {"consent": "denied", "policy_version": "shop-analytics-v1"}
    assert (await client.get("/v1/shop/analytics-consent")).json()["consent"] == "denied"
    old_token_attempt = await client.post(
        "/v1/shop/track", headers={"Cookie": f"{ANALYTICS_CONSENT_COOKIE}={token_before_withdrawal}"},
        json={**event, "idempotency_key": "consent-event-old-token"})
    assert old_token_attempt.status_code == 204
    assert await db_session.scalar(select(AnalyticsEvent).where(
        AnalyticsEvent.idempotency_key == "consent-event-old-token")) is None

    regranted = await client.post("/v1/shop/analytics-consent",
                                  headers={"Origin": origin}, json={"consent": "granted"})
    token_after_regrant = _cookie_token(regranted)
    assert token_after_regrant != token_before_withdrawal
    await db_session.rollback()
    old_receipt = await db_session.scalar(select(ShopAnalyticsConsentReceipt).where(
        ShopAnalyticsConsentReceipt.token_hash == token_before_withdrawal_hash))
    assert old_receipt is not None
    assert old_receipt.status == "denied" and old_receipt.revoked_at is not None
    assert token_before_withdrawal not in old_receipt.token_hash

    regranted_event = await client.post(
        "/v1/shop/track", json={**event, "idempotency_key": "consent-event-2"})
    assert regranted_event.status_code == 204
    assert await db_session.scalar(select(AnalyticsEvent).where(
        AnalyticsEvent.idempotency_key == "consent-event-2")) is not None
