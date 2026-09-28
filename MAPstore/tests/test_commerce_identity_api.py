"""Black-box tests for the standalone Commerce identity API."""
import importlib
import re

import httpx
import pytest
import fakeredis.aioredis
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from datetime import datetime, timezone


COMMERCE_KEY = "commerce-identity-test-key-with-32-bytes-minimum"


@pytest.fixture
async def identity_client(tmp_path, monkeypatch):
    monkeypatch.setenv("COMMERCE_JWT_KEYS", '{"commerce-test":"' +
                       COMMERCE_KEY + '"}')
    monkeypatch.setenv("COMMERCE_JWT_ACTIVE_KID", "commerce-test")
    monkeypatch.setenv("COMMERCE_OTP_PEPPER", COMMERCE_KEY)
    monkeypatch.setenv("JWT_SECRET", "legacy-thor-test-key-with-32-bytes-minimum")
    module = importlib.import_module("MAPstore.identity.models")
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'identity.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(module.Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    sent_emails = []

    async def capture_email(recipient: str, subject: str, body: str):
        sent_emails.append((recipient, subject, body))

    app_module = importlib.import_module("MAPstore.identity.app")
    from MAPstore.core.config import settings
    monkeypatch.setattr(settings, "COMMERCE_OTP_PEPPER", COMMERCE_KEY)
    app = app_module.create_app(factory, redis_provider=lambda: redis,
                                email_sender=capture_email)
    async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://commerce-identity.test") as client:
        yield client, factory, redis, sent_emails
    await redis.aclose()
    await engine.dispose()


async def _send_code(client, sent_emails, email):
    before = len(sent_emails)
    response = await client.post("/v1/auth/email-code", json={"email": email})
    assert response.status_code == 200, response.text
    assert "debug_code" not in response.json()
    assert len(sent_emails) == before + 1
    recipient, _subject, body = sent_emails[-1]
    assert recipient == email.lower()
    match = re.search(r"验证码是：([0-9]{6})", body)
    assert match, body
    return match.group(1)


async def _register(client, sent_emails, email, *, tenant_name=None):
    code = await _send_code(client, sent_emails, email)
    payload = {"email": email, "password": "StrongPassword123!", "code": code}
    if tenant_name:
        payload["tenant_name"] = tenant_name
    return await client.post("/v1/auth/register", json=payload)


async def test_register_login_refresh_rotation_and_logout(identity_client):
    client, _factory, _redis, sent_emails = identity_client
    registration = await _register(client, sent_emails, "Buyer@Example.com",
                                   tenant_name="Buyer Store")
    assert registration.status_code == 201, registration.text
    registered = registration.json()
    assert set(registered) == {"user_id", "tenant_id"}

    login = await client.post("/v1/auth/login", json={
        "email": "buyer@example.com", "password": "StrongPassword123!",
    })
    assert login.status_code == 200, login.text
    first = login.json()
    assert first["user_id"] == registered["user_id"]
    assert first["tenant_id"] == registered["tenant_id"]
    assert first["access_token"] and first["refresh_token"]

    assert first["tenants"][0]["role"] == "owner"

    refresh = await client.post("/v1/auth/refresh", json={
        "refresh_token": first["refresh_token"],
    })
    assert refresh.status_code == 200, refresh.text
    second = refresh.json()
    assert second["refresh_token"] != first["refresh_token"]

    replay = await client.post("/v1/auth/refresh", json={
        "refresh_token": first["refresh_token"],
    })
    assert replay.status_code == 401

    headers = {"Authorization": f"Bearer {second['access_token']}"}
    assert (await client.get("/v1/auth/me", headers=headers)).status_code == 200
    logout = await client.post(
        "/v1/auth/logout", headers=headers,
        json={"refresh_token": second["refresh_token"]})
    assert logout.status_code == 204
    assert (await client.get(
        "/v1/auth/me", headers=headers)).status_code == 401


async def test_unknown_or_wrong_password_is_generic_and_disabled_user_is_blocked(
        identity_client):
    client, factory, _redis, sent_emails = identity_client
    unknown = await client.post("/v1/auth/login", json={
        "email": "nobody@example.com", "password": "WrongPassword123!",
    })
    assert unknown.status_code == 401
    assert "password" not in unknown.text.lower()

    registration = await _register(client, sent_emails, "disabled@example.com")
    assert registration.status_code == 201, registration.text
    models = importlib.import_module("MAPstore.identity.models")
    async with factory() as db:
        user = await db.get(models.User, registration.json()["user_id"])
        user.disabled_at = datetime.now(timezone.utc)
        await db.commit()

    response = await client.post("/v1/auth/login", json={
        "email": "disabled@example.com", "password": "StrongPassword123!",
    })
    assert response.status_code == 403


async def test_logout_without_credentials_is_idempotent(identity_client):
    client, _factory, _redis, _sent_emails = identity_client
    response = await client.post("/v1/auth/logout")
    assert response.status_code == 204


async def test_switch_tenant_issues_tokens_only_for_existing_membership(
        identity_client):
    client, _factory, _redis, sent_emails = identity_client
    registration = await _register(client, sent_emails, "tenant@example.com",
                                   tenant_name="First Store")
    login = await client.post("/v1/auth/login", json={
        "email": "tenant@example.com", "password": "StrongPassword123!",
    })
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    rejected = await client.post("/v1/auth/switch-tenant", headers=headers,
                                 json={"tenant_id": "not-a-member"})
    assert rejected.status_code == 403

    switched = await client.post("/v1/auth/switch-tenant", headers=headers,
                                 json={"tenant_id": registration.json()["tenant_id"]})
    assert switched.status_code == 200, switched.text
    assert switched.json()["access_token"]
    assert switched.json()["refresh_token"]


async def test_erp_session_returns_only_the_active_commerce_account_scope(
        identity_client):
    client, _factory, _redis, sent_emails = identity_client
    registration = await _register(client, sent_emails, "erp-merchant@example.com",
                                   tenant_name="Merchant Store")
    login = await client.post("/v1/auth/login", json={
        "email": "erp-merchant@example.com", "password": "StrongPassword123!",
    })
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    response = await client.post("/v1/auth/erp-session", headers=headers, json={})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["account_type"] == "merchant"
    assert body["tenant_id"] == registration.json()["tenant_id"]
    assert body["store_access"] is True
    assert body["tenants"] == [{
        "id": registration.json()["tenant_id"], "name": "Merchant Store",
        "role": "owner", "commerce_kind": "merchant",
    }]
    assert "padm" not in response.text


async def test_erp_scope_hides_merchant_membership_when_self_operated_exists(
        identity_client):
    client, factory, _redis, sent_emails = identity_client
    registration = await _register(client, sent_emails, "mixed-scope@example.com",
                                   tenant_name="Merchant Store")
    models = importlib.import_module("MAPstore.identity.models")
    async with factory() as db:
        merchant = await db.get(models.Tenant, registration.json()["tenant_id"])
        self_store = models.Tenant(name="Owned Store", slug="owned-store",
                                   commerce_kind="self_operated")
        db.add(self_store)
        await db.flush()
        db.add(models.TenantMember(tenant_id=self_store.id,
                                   user_id=registration.json()["user_id"],
                                   role="admin"))
        await db.commit()
        self_store_id = self_store.id
        assert merchant.commerce_kind == "merchant"
    login = await client.post("/v1/auth/login", json={
        "email": "mixed-scope@example.com", "password": "StrongPassword123!",
    })
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    response = await client.post("/v1/auth/erp-session", headers=headers, json={})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["account_type"] == "self_operated"
    assert body["tenant_id"] == self_store_id
    assert [item["id"] for item in body["tenants"]] == [self_store_id]

    denied = await client.post("/v1/auth/erp-session", headers=headers,
                               json={"tenant_id": registration.json()["tenant_id"]})
    assert denied.status_code == 403
    denied_switch = await client.post("/v1/auth/switch-tenant", headers=headers,
                                      json={"tenant_id": registration.json()["tenant_id"]})
    assert denied_switch.status_code == 403


async def test_commerce_admin_is_separate_from_tenant_membership_authority(
        identity_client):
    client, factory, _redis, sent_emails = identity_client
    registration = await _register(client, sent_emails, "commerce-admin@example.com",
                                   tenant_name="Admin Store")
    models = importlib.import_module("MAPstore.identity.models")
    async with factory() as db:
        user = await db.get(models.User, registration.json()["user_id"])
        user.is_commerce_admin = True
        await db.commit()
    login = await client.post("/v1/auth/login", json={
        "email": "commerce-admin@example.com", "password": "StrongPassword123!",
    })
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    response = await client.post("/v1/auth/erp-session", headers=headers, json={})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["account_type"] == "platform_manager"
    assert body["store_access"] is False
    assert body["tenants"] == []
    assert body["access_token"]
    claims = importlib.import_module("MAPstore.identity.tokens").verify_access(
        body["access_token"])
    assert claims["commerce_admin"] is True
    assert "padm" not in claims
    denied = await client.post("/v1/auth/erp-session", headers=headers,
                               json={"tenant_id": "another-tenant"})
    assert denied.status_code == 403


async def test_erp_identity_profile_and_tenant_creation_are_commerce_scoped(
        identity_client):
    client, _factory, _redis, sent_emails = identity_client
    await _register(client, sent_emails, "tenant-create@example.com",
                    tenant_name="Initial Store")
    login = await client.post("/v1/auth/login", json={
        "email": "tenant-create@example.com", "password": "StrongPassword123!",
    })
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    profile = await client.get("/v1/auth/erp-identity", headers=headers)
    assert profile.status_code == 200, profile.text
    assert profile.json()["account_type"] == "merchant"
    assert profile.json()["tenants"][0]["commerce_kind"] == "merchant"

    created = await client.post("/v1/auth/tenants", headers=headers,
                                json={"name": "Second Store"})
    assert created.status_code == 201, created.text
    assert created.json()["tenant_id"]
    assert created.json()["access_token"]
    assert created.json()["refresh_token"]
    claims = importlib.import_module("MAPstore.identity.tokens").verify_access(
        created.json()["access_token"])
    assert claims["tid"] == created.json()["tenant_id"]

    switched = await client.post("/v1/auth/switch-tenant", headers=headers,
                                 json={"tenant_id": created.json()["tenant_id"]})
    assert switched.status_code == 200, switched.text


async def test_erp_admin_cannot_create_or_switch_into_store_without_membership(
        identity_client):
    client, factory, _redis, sent_emails = identity_client
    registration = await _register(client, sent_emails, "manager@example.com",
                                   tenant_name="Manager Store")
    models = importlib.import_module("MAPstore.identity.models")
    async with factory() as db:
        user = await db.get(models.User, registration.json()["user_id"])
        user.is_commerce_admin = True
        await db.commit()
    login = await client.post("/v1/auth/login", json={
        "email": "manager@example.com", "password": "StrongPassword123!",
    })
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    create = await client.post("/v1/auth/tenants", headers=headers,
                               json={"name": "Forbidden Store"})
    assert create.status_code == 403
    profile = await client.get("/v1/auth/erp-identity", headers=headers)
    assert profile.status_code == 200
    assert profile.json()["account_type"] == "platform_manager"
    assert profile.json()["tenants"] == []


async def test_service_introspection_returns_live_commerce_authorization(
        identity_client):
    client, _factory, _redis, sent_emails = identity_client
    await _register(client, sent_emails, "service-auth@example.com",
                    tenant_name="Authorized Store")
    login = await client.post("/v1/auth/login", json={
        "email": "service-auth@example.com", "password": "StrongPassword123!",
    })
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    response = await client.get("/v1/auth/validate", headers=headers)

    assert response.status_code == 200, response.text
    assert response.json() == {
        "user_id": login.json()["user_id"],
        "tenant_id": login.json()["tenant_id"],
        "role": "owner", "account_type": "merchant",
        "commerce_admin": False, "store_access": True,
        "actor_kind": "user",
    }
    assert response.headers["cache-control"] == "no-store"


async def test_service_introspection_rejects_tenant_outside_new_account_scope(
        identity_client):
    client, factory, _redis, sent_emails = identity_client
    registration = await _register(client, sent_emails, "stale-scope@example.com",
                                   tenant_name="Merchant Store")
    login = await client.post("/v1/auth/login", json={
        "email": "stale-scope@example.com", "password": "StrongPassword123!",
    })
    models = importlib.import_module("MAPstore.identity.models")
    async with factory() as db:
        self_store = models.Tenant(name="Owned Store", slug="scope-owned-store",
                                   commerce_kind="self_operated")
        db.add(self_store)
        await db.flush()
        db.add(models.TenantMember(tenant_id=self_store.id,
                                   user_id=registration.json()["user_id"],
                                   role="admin"))
        await db.commit()

    response = await client.get("/v1/auth/validate", headers={
        "Authorization": f"Bearer {login.json()['access_token']}"})

    assert response.status_code == 403


async def test_invalid_commerce_signing_configuration_fails_closed_as_unavailable(
        identity_client, monkeypatch):
    client, _factory, _redis, sent_emails = identity_client
    registration = await _register(client, sent_emails, "key@example.com")
    login = await client.post("/v1/auth/login", json={
        "email": "key@example.com", "password": "StrongPassword123!",
    })
    monkeypatch.delenv("COMMERCE_JWT_KEYS")

    response = await client.get("/v1/auth/me", headers={
        "Authorization": f"Bearer {login.json()['access_token']}"})
    assert response.status_code == 503


async def test_readiness_fails_when_identity_redis_is_unavailable(identity_client):
    _client, factory, _redis, _sent_emails = identity_client
    app_module = importlib.import_module("MAPstore.identity.app")

    def unavailable_redis():
        raise ConnectionError("redis unavailable")

    app = app_module.create_app(factory, redis_provider=unavailable_redis)
    async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://commerce-identity.test") as client:
        response = await client.get("/readyz")
        assert response.status_code == 503


async def test_readiness_fails_when_commerce_signing_keyring_is_unavailable(
        identity_client, monkeypatch):
    _client, factory, redis, _sent_emails = identity_client
    monkeypatch.delenv("COMMERCE_JWT_KEYS")
    app_module = importlib.import_module("MAPstore.identity.app")
    async def capture_email(_recipient, _subject, _body):
        return None

    app = app_module.create_app(factory, redis_provider=lambda: redis,
                                email_sender=capture_email)
    async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://commerce-identity.test") as client:
        response = await client.get("/readyz")
    assert response.status_code == 503


async def test_email_verification_gates_registration_and_is_single_use(
        identity_client):
    client, _factory, redis, sent_emails = identity_client
    code = await _send_code(client, sent_emails, "verified@example.com")

    missing = await client.post("/v1/auth/register", json={
        "email": "verified@example.com", "password": "StrongPassword123!",
    })
    assert missing.status_code == 400

    wrong = await client.post("/v1/auth/register", json={
        "email": "verified@example.com", "password": "StrongPassword123!",
        "code": "000000" if code != "000000" else "000001",
    })
    assert wrong.status_code == 400

    valid = await client.post("/v1/auth/register", json={
        "email": "verified@example.com", "password": "StrongPassword123!",
        "code": code,
    })
    assert valid.status_code == 201, valid.text
    assert await redis.get("commerce:identity:otp:verified@example.com") is None

    replay = await client.post("/v1/auth/register", json={
        "email": "verified@example.com", "password": "StrongPassword123!",
        "code": code,
    })
    assert replay.status_code == 400


async def test_email_code_login_creates_passwordless_commerce_account(identity_client):
    client, factory, _redis, sent_emails = identity_client
    code = await _send_code(client, sent_emails, "otp-only@example.com")

    response = await client.post("/v1/auth/login-code", json={
        "email": "otp-only@example.com", "code": code,
    })
    assert response.status_code == 200, response.text
    assert response.json()["access_token"]
    models = importlib.import_module("MAPstore.identity.models")
    async with factory() as db:
        user = await db.get(models.User, response.json()["user_id"])
        assert user.email == "otp-only@example.com"
        assert user.password_hash is None


async def test_email_code_refuses_to_use_unkeyed_otp_hash(identity_client,
                                                          monkeypatch):
    client, _factory, _redis, sent_emails = identity_client
    from MAPstore.core.config import settings
    monkeypatch.setattr(settings, "COMMERCE_OTP_PEPPER", "")

    response = await client.post("/v1/auth/email-code", json={
        "email": "unkeyed@example.com",
    })
    assert response.status_code == 503
    assert sent_emails == []


async def test_identity_readiness_requires_configured_email_delivery(
        identity_client, monkeypatch):
    _client, factory, redis, _sent_emails = identity_client
    from MAPstore.core.config import settings
    monkeypatch.setattr(settings, "COMMERCE_SMTP_HOST", "")
    app_module = importlib.import_module("MAPstore.identity.app")
    app = app_module.create_app(factory, redis_provider=lambda: redis)
    async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://commerce-identity.test") as client:
        response = await client.get("/readyz")
    assert response.status_code == 503
