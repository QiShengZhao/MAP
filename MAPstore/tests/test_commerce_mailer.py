"""Commerce owns SMTP configuration and never falls back to Thor mailer."""
import pytest


def _configure(settings, monkeypatch, **values):
    defaults = {
        "ENV": "production",
        "COMMERCE_SMTP_HOST": "",
        "COMMERCE_SMTP_PORT": 465,
        "COMMERCE_SMTP_USER": "",
        "COMMERCE_SMTP_PASSWORD": "",
        "COMMERCE_SMTP_FROM": "",
        "COMMERCE_PLATFORM_ADMIN_EMAILS": "",
    }
    defaults.update(values)
    for key, value in defaults.items():
        monkeypatch.setattr(settings, key, value)


def test_commerce_smtp_readiness_is_secret_free(monkeypatch):
    from MAPstore.core import mailer

    _configure(mailer.settings, monkeypatch,
               COMMERCE_SMTP_PASSWORD="hidden-password")
    status = mailer.smtp_configuration_status()
    assert status == {"ready": False, "reason": "missing_host"}
    assert "hidden-password" not in str(status)


def test_commerce_smtp_requires_valid_transport_and_complete_auth(monkeypatch):
    from MAPstore.core import mailer

    _configure(mailer.settings, monkeypatch,
               COMMERCE_SMTP_HOST="smtp.example.test",
               COMMERCE_SMTP_FROM="noreply@example.test",
               COMMERCE_SMTP_USER="mailer@example.test")
    assert mailer.smtp_configuration_status() == {
        "ready": False, "reason": "incomplete_auth"}

    monkeypatch.setattr(mailer.settings, "COMMERCE_SMTP_PASSWORD", "secret")
    monkeypatch.setattr(mailer.settings, "COMMERCE_SMTP_PORT", 2525)
    assert mailer.smtp_configuration_status() == {
        "ready": False, "reason": "invalid_port"}

    monkeypatch.setattr(mailer.settings, "COMMERCE_SMTP_PORT", 587)
    assert mailer.smtp_configuration_status() == {
        "ready": True, "reason": "configured"}


@pytest.mark.asyncio
async def test_commerce_email_fails_closed_when_smtp_is_unconfigured(monkeypatch):
    from MAPstore.core import mailer

    _configure(mailer.settings, monkeypatch, COMMERCE_SMTP_HOST="")
    with pytest.raises(mailer.MailNotConfigured):
        await mailer.send_email("buyer@example.test", "subject", "body")
