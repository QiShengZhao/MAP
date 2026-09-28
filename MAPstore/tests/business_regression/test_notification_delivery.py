"""P1 notification transport and outbox delivery contracts."""
from types import SimpleNamespace

import httpx
import pytest

from MAPstore.core.config import settings
from MAPstore.backend.domain.e1_notifications import NotificationMessage
from MAPstore.services.shop_erp import apac_market as apac


pytestmark = pytest.mark.asyncio


def _provider(channel: str = "line", *, config: dict | None = None):
    return SimpleNamespace(
        id=f"{channel}-provider", code=f"{channel}-main", channel=channel,
        enabled=True, config=config or {}, secret_ciphertext="",
    )


def _message(channel: str = "line", *, recipient: str = "recipient-1"):
    return NotificationMessage(
        id="message-1", tenant_id="tenant-1", provider_id=f"{channel}-provider",
        channel=channel, recipient=recipient, subject="Subject", body="Hello",
        payload={}, idempotency_key="idem-1",
    )


async def test_unconfigured_email_is_retryable_and_never_log_success(monkeypatch):
    monkeypatch.setattr(settings, "COMMERCE_SMTP_HOST", "")
    async def should_not_call(*args):
        raise AssertionError("SMTP mailer must not be bypassed by a log fallback")
    monkeypatch.setattr(apac, "send_email", should_not_call)
    message = _message("email", recipient="buyer@example.test")
    provider = _provider("email")
    result = await apac._deliver(message, provider)
    assert result.status == "retryable"
    assert "missing_host" in result.error


async def test_provider_and_message_json_reject_plaintext_credentials(db_session):
    with pytest.raises(ValueError, match="not allowed"):
        await apac.register_provider(
            db_session, tenant_id="tenant-notification", code="line-raw",
            channel="line", config={"access_token": "do-not-store"})
    await apac.register_provider(
        db_session, tenant_id="tenant-notification", code="line-safe",
        channel="line", enabled=True)
    with pytest.raises(ValueError, match="not allowed"):
        await apac.enqueue_notification(
            db_session, tenant_id="tenant-notification", channel="line",
            recipient="recipient-1", body="Hello", idempotency_key="idem-raw",
            payload={"nested": {"password": "do-not-store"}})


async def test_injected_provider_success_persists_receipt_and_is_idempotent(
        db_session):
    calls = 0

    async def fake_adapter(message, provider):
        nonlocal calls
        calls += 1
        return apac.DeliveryResult.success("provider-message-123")

    apac.register_notification_adapter("line-main", fake_adapter)
    try:
        await apac.register_provider(
            db_session, tenant_id="tenant-notification", code="line-main",
            channel="line", enabled=True)
        rows = await apac.enqueue_notification(
            db_session, tenant_id="tenant-notification", channel="line",
            recipient="recipient-1", body="Hello", idempotency_key="idem-ok")
        assert await apac.dispatch_pending(db_session) == 1
        assert rows[0].status == "sent"
        assert rows[0].provider_message_id == "provider-message-123"
        # A repeated dispatch sees the durable sent state and cannot send a
        # duplicate, even though the transaction has not been reopened.
        assert await apac.dispatch_pending(db_session) == 0
        assert calls == 1
    finally:
        apac.unregister_notification_adapter("line-main")


async def test_line_429_honours_retry_after_without_token_in_url(monkeypatch):
    monkeypatch.setattr(settings, "COMMERCE_LINE_CHANNEL_ACCESS_TOKEN", "line-secret")
    seen = {}

    def handler(request: httpx.Request):
        seen["url"] = str(request.url)
        seen["authorization"] = request.headers.get("authorization")
        return httpx.Response(429, headers={"Retry-After": "17"})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        apac.httpx, "AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handler),
                                     **kwargs),
    )
    result = await apac.LineMessagingAdapter().deliver(
        _message("line"), _provider("line"))
    assert result.status == "retryable"
    assert result.retry_after_seconds == 17
    assert "line-secret" not in seen["url"]
    assert seen["authorization"] == "Bearer line-secret"


async def test_whatsapp_permanent_4xx_is_not_retried(monkeypatch):
    monkeypatch.setattr(settings, "COMMERCE_WHATSAPP_ACCESS_TOKEN", "wa-secret")

    def handler(request: httpx.Request):
        return httpx.Response(400, json={"error": {"message": "bad token"}})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        apac.httpx, "AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handler),
                                     **kwargs),
    )
    result = await apac.WhatsAppCloudAdapter().deliver(
        _message("whatsapp", recipient="15551234567"),
        _provider("whatsapp", config={"phone_number_id": "12345"}),
    )
    assert result.status == "permanent"
    assert "http_status=400" in result.error
    assert "bad token" not in result.error


async def test_provider_endpoint_cannot_exfiltrate_bearer_token(monkeypatch):
    monkeypatch.setattr(settings, "COMMERCE_LINE_CHANNEL_ACCESS_TOKEN", "line-secret")
    called = False

    def handler(request: httpx.Request):
        nonlocal called
        called = True
        return httpx.Response(200)

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        apac.httpx, "AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handler),
                                     **kwargs),
    )
    result = await apac.LineMessagingAdapter().deliver(
        _message("line"),
        _provider("line", config={"endpoint": "https://attacker.example/push"}),
    )
    assert result.status == "permanent"
    assert "host is not allowed" in result.error
    assert called is False
