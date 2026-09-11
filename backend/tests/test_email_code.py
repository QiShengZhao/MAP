"""邮箱验证码（注册强制校验 + 验证码登录）端点测试。"""
import asyncio

import pytest

from thor_platform.config import settings
from thor.security.jwt_keys import verify

PWD = "Abcdef123!x"


async def _get_code(client, redis, email: str) -> str:
    r = await client.post("/v1/auth/email-code", json={"email": email})
    assert r.status_code == 200, r.text
    # test 环境未配 SMTP → 回显 debug_code，且与 Redis 一致
    code = r.json()["debug_code"]
    assert code == await redis.get(f"auth:otp:{email}")
    return code


async def test_email_code_debug_echo(client, redis):
    code = await _get_code(client, redis, "a@b.com")
    assert len(code) == 6 and code.isdigit()
    assert settings.EMAIL_CODE_TTL_SECONDS > 0


async def test_register_requires_code_when_enforced(client, redis, monkeypatch):
    monkeypatch.setattr(settings, "REQUIRE_EMAIL_CODE", True)

    r = await client.post("/v1/auth/register", json={
        "email": "u1@b.com", "password": PWD})
    assert r.status_code == 400

    code = await _get_code(client, redis, "u1@b.com")
    r = await client.post("/v1/auth/register", json={
        "email": "u1@b.com", "password": PWD, "code": "000000"})
    assert r.status_code == 400  # 错误验证码（正确码仍保留）

    r = await client.post("/v1/auth/register", json={
        "email": "u1@b.com", "password": PWD, "code": code})
    assert r.status_code == 201, r.text

    # 验证码一次性：复用同一 code 再注册（换邮箱也无效）
    r = await client.post("/v1/auth/register", json={
        "email": "u2@b.com", "password": PWD, "code": code})
    assert r.status_code == 400


async def test_login_code_existing_user(client, redis):
    await client.post("/v1/auth/register", json={
        "email": "u3@b.com", "password": PWD})

    code = await _get_code(client, redis, "u3@b.com")
    r = await client.post("/v1/auth/login-code",
                          json={"email": "u3@b.com", "code": code})
    assert r.status_code == 200, r.text
    claims = verify(r.json()["access_token"])
    assert claims["role"] == "owner"

    # 密码登录与验证码登录为同一账号
    rl = await client.post("/v1/auth/login",
                           json={"email": "u3@b.com", "password": PWD})
    assert verify(rl.json()["access_token"])["sub"] == claims["sub"]


async def test_login_code_auto_registers_new_email(client, redis):
    code = await _get_code(client, redis, "new@overseas.dev")
    r = await client.post("/v1/auth/login-code",
                          json={"email": "new@overseas.dev", "code": code})
    assert r.status_code == 200, r.text
    body = r.json()
    assert verify(body["access_token"])["role"] == "owner"
    assert body["tenants"][0]["role"] == "owner"


async def test_login_code_lockout_after_5_failures(client, redis):
    await _get_code(client, redis, "u4@b.com")
    for _ in range(5):
        r = await client.post("/v1/auth/login-code",
                              json={"email": "u4@b.com", "code": "999999"})
        assert r.status_code == 400
    r = await client.post("/v1/auth/login-code",
                          json={"email": "u4@b.com", "code": "999999"})
    assert r.status_code == 429


async def test_email_code_503_when_production_without_smtp(client, monkeypatch):
    monkeypatch.setattr(settings, "ENV", "production")
    monkeypatch.setattr(settings, "SMTP_HOST", "")
    r = await client.post("/v1/auth/email-code", json={"email": "u5@b.com"})
    assert r.status_code == 503


async def test_mailer_async_timeout_is_bounded_and_stable(monkeypatch):
    """Blocking SMTP may outlive its worker thread, but not the HTTP request."""
    from thor.security import mailer

    monkeypatch.setattr(settings, "ENV", "production")
    monkeypatch.setattr(settings, "SMTP_HOST", "smtp.example.test")
    monkeypatch.setattr(settings, "SMTP_PORT", 465)
    monkeypatch.setattr(settings, "SMTP_FROM", "noreply@example.test")
    monkeypatch.setattr(settings, "SMTP_USER", "")
    monkeypatch.setattr(settings, "SMTP_PASSWORD", "")

    called = {}

    async def fake_to_thread(func, *args):
        called["func"] = func
        called["args"] = args
        await asyncio.Future()  # never completes; wait_for must own the bound

    real_wait_for = asyncio.wait_for

    async def fast_wait_for(awaitable, timeout):
        called["timeout"] = timeout
        return await real_wait_for(awaitable, timeout=0.01)

    monkeypatch.setattr(mailer.asyncio, "to_thread", fake_to_thread)
    monkeypatch.setattr(mailer.asyncio, "wait_for", fast_wait_for)

    with pytest.raises(mailer.MailDeliveryError, match="SMTP delivery timed out"):
        await mailer.send_email("buyer@example.test", "subject", "body")

    assert called["func"] is mailer._send_sync
    assert called["args"] == ("buyer@example.test", "subject", "body")
    assert called["timeout"] == mailer.SMTP_REQUEST_TIMEOUT_SECONDS


async def test_email_code_smtp_timeout_returns_stable_502_json(
        client, monkeypatch):
    """SMTP internals never escape as proxy HTML, stack text, or secrets."""
    from thor.platform.api import routes_auth

    monkeypatch.setattr(settings, "ENV", "production")
    monkeypatch.setattr(settings, "SMTP_HOST", "smtp.example.test")
    monkeypatch.setattr(settings, "SMTP_PORT", 465)
    monkeypatch.setattr(settings, "SMTP_FROM", "noreply@example.test")
    monkeypatch.setattr(settings, "SMTP_USER", "mailer@example.test")
    monkeypatch.setattr(settings, "SMTP_PASSWORD", "must-not-leak")

    async def timeout(*args, **kwargs):
        raise TimeoutError("SMTP delivery timed out at smtp.example.test:465; must-not-leak")

    monkeypatch.setattr(routes_auth, "send_email", timeout)
    response = await client.post(
        "/v1/auth/email-code", json={"email": "timeout@example.com"})

    assert response.status_code == 502
    assert response.headers["content-type"].startswith("application/json")
    assert response.json() == {"detail": "failed to send verification code"}
    assert "smtp.example.test" not in response.text
    assert "must-not-leak" not in response.text


async def test_phone_code_and_login_auto_register(client, redis):
    # 手机号发码（test 环境未配 Twilio → 回显 debug_code）
    r = await client.post("/v1/auth/email-code", json={"email": "+8613800001111"})
    assert r.status_code == 200, r.text
    code = r.json()["debug_code"]
    assert code == await redis.get("auth:otp:+8613800001111")

    # 手机号验证码登录即注册，签发 owner JWT
    r = await client.post("/v1/auth/login-code",
                          json={"email": "+8613800001111", "code": code})
    assert r.status_code == 200, r.text
    body = r.json()
    assert verify(body["access_token"])["role"] == "owner"
    assert body["tenants"][0]["role"] == "owner"


async def test_email_code_invalid_target(client):
    r = await client.post("/v1/auth/email-code", json={"email": "not-valid"})
    assert r.status_code == 422


async def test_phone_code_503_when_production_without_sms(client, monkeypatch):
    monkeypatch.setattr(settings, "ENV", "production")
    monkeypatch.setattr(settings, "TWILIO_ACCOUNT_SID", "")
    r = await client.post("/v1/auth/email-code", json={"email": "+14155552671"})
    assert r.status_code == 503
