"""Order-owned payment mail must not cross the service boundary or block pay."""

from types import SimpleNamespace

import pytest


def _order(**overrides):
    values = {
        "guest_email": "",
        "user_id": "",
        "order_no": "SHOP-MAIL-1",
        "total_cents": 1200,
        "shipping_fee_cents": 200,
        "currency": "USD",
        "address": {"name": "Buyer", "country": "US"},
    }
    values.update(overrides)
    return SimpleNamespace(**values)


@pytest.mark.asyncio
async def test_guest_paid_mail_uses_order_snapshot_without_user_lookup(
        monkeypatch):
    from MAPstore.backend.platform_services import shop_mail

    sent = {}

    async def send(to, subject, body):
        sent["to"] = to

    monkeypatch.setattr(shop_mail, "send_email", send)
    # A DB object with no get() method proves guest mail does not query User.
    await shop_mail.notify_paid(object(), _order(guest_email="guest@example.com"), [])

    assert sent["to"] == "guest@example.com"


@pytest.mark.asyncio
async def test_login_paid_mail_uses_platform_user_brief(monkeypatch):
    from thor.platform.infra import service_client
    from MAPstore.backend.platform_services import shop_mail

    called = {}

    async def user_brief(user_id, db=None):
        called["user_id"] = user_id
        called["db"] = db
        return {"email": "login@example.com"}

    sent = {}

    async def send(to, subject, body):
        sent["to"] = to

    monkeypatch.setattr(service_client.platform_client, "user_brief", user_brief)
    monkeypatch.setattr(shop_mail, "send_email", send)
    db = object()
    await shop_mail.notify_paid(db, _order(user_id="user-1"), [])

    assert called == {"user_id": "user-1", "db": db}
    assert sent["to"] == "login@example.com"


@pytest.mark.asyncio
async def test_platform_user_lookup_failure_does_not_raise_or_send(
        monkeypatch):
    from thor.platform.infra import service_client
    from MAPstore.backend.platform_services import shop_mail

    async def unavailable(user_id, db=None):
        raise RuntimeError("platform unavailable")

    sent = []

    async def send(*args):
        sent.append(args)

    monkeypatch.setattr(service_client.platform_client, "user_brief", unavailable)
    monkeypatch.setattr(shop_mail, "send_email", send)

    await shop_mail.notify_paid(object(), _order(user_id="user-2"), [])

    assert sent == []


def test_production_smtp_configuration_is_secret_free_and_fail_closed(
        monkeypatch):
    from MAPstore.core.mailer import settings, smtp_configuration_status

    monkeypatch.setattr(settings, "ENV", "production")
    monkeypatch.setattr(settings, "COMMERCE_SMTP_HOST", "")
    monkeypatch.setattr(settings, "COMMERCE_SMTP_FROM", "")
    monkeypatch.setattr(settings, "COMMERCE_SMTP_USER", "")
    monkeypatch.setattr(settings, "COMMERCE_SMTP_PASSWORD", "")
    monkeypatch.setattr(settings, "COMMERCE_PLATFORM_ADMIN_EMAILS", "")

    status = smtp_configuration_status(require_admin_recipients=True)
    assert status == {"ready": False, "reason": "missing_host"}
    assert not any(secret in str(status)
                   for secret in ("smtp.example", "password", "recipient"))


def test_production_smtp_configuration_requires_sender_auth_pair(
        monkeypatch):
    from MAPstore.core.mailer import settings, smtp_configuration_status

    monkeypatch.setattr(settings, "ENV", "production")
    monkeypatch.setattr(settings, "COMMERCE_SMTP_HOST", "smtp.example.test")
    monkeypatch.setattr(settings, "COMMERCE_SMTP_PORT", 465)
    monkeypatch.setattr(settings, "COMMERCE_SMTP_FROM", "noreply@example.test")
    monkeypatch.setattr(settings, "COMMERCE_SMTP_USER", "mailer@example.test")
    monkeypatch.setattr(settings, "COMMERCE_SMTP_PASSWORD", "")
    monkeypatch.setattr(settings, "COMMERCE_PLATFORM_ADMIN_EMAILS",
                        "ops@example.test")

    assert smtp_configuration_status(require_admin_recipients=True) == {
        "ready": False, "reason": "incomplete_auth"}
    monkeypatch.setattr(settings, "COMMERCE_SMTP_PASSWORD", "configured-secret")
    assert smtp_configuration_status(require_admin_recipients=True) == {
        "ready": True, "reason": "configured"}


@pytest.mark.asyncio
async def test_shop_order_readyz_exposes_missing_smtp_as_release_blocker(
        client, monkeypatch):
    import httpx
    from MAPstore.core.mailer import settings
    from MAPstore.services.shop_order import main as order_main

    monkeypatch.setattr(settings, "ENV", "production")
    monkeypatch.setattr(settings, "COMMERCE_SMTP_HOST", "")
    monkeypatch.setattr(settings, "COMMERCE_SMTP_FROM", "")
    monkeypatch.setattr(settings, "COMMERCE_SMTP_USER", "")
    monkeypatch.setattr(settings, "COMMERCE_SMTP_PASSWORD", "")
    monkeypatch.setattr(settings, "COMMERCE_PLATFORM_ADMIN_EMAILS", "")

    class ReadyRedis:
        async def ping(self):
            return True

    async def ready_db(_domain):
        return None

    async def ready_redis():
        return ReadyRedis()

    monkeypatch.setattr(order_main, "check_database_readiness", ready_db)
    monkeypatch.setattr(order_main, "get_redis", ready_redis)

    async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=order_main.app),
            base_url="http://shop-order") as order_client:
        response = await order_client.get("/readyz")
    assert response.status_code == 503
    payload = response.json()
    assert payload["detail"] == "notifications unavailable"
    assert payload["error"]["details"] == {
        "component": "smtp",
        "status": "missing_host",
        "release_blocker": "smtp_configuration",
    }
