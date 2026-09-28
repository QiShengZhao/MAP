"""Commerce-only owner DTOs and Bearer-authorized identity management."""
from __future__ import annotations

from datetime import datetime, timezone
import importlib
from pathlib import Path

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from MAPstore.identity import models


ROOT = Path(__file__).resolve().parents[2]
COMMERCE_TOKEN = "commerce-internal-owner-test-credential-32-bytes"
LEGACY_TOKEN = "legacy-internal-owner-test-credential-32-bytes"
JWT_KEY = "commerce-owner-access-signing-test-key-32-bytes"


@pytest.fixture
async def owner_api(tmp_path, monkeypatch):
    monkeypatch.setenv("COMMERCE_JWT_KEYS", '{"owner-test":"' + JWT_KEY + '"}')
    monkeypatch.setenv("COMMERCE_JWT_ACTIVE_KID", "owner-test")
    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", COMMERCE_TOKEN)
    monkeypatch.setenv("INTERNAL_TOKEN", LEGACY_TOKEN)
    from MAPstore.core.config import settings
    if hasattr(settings, "COMMERCE_INTERNAL_TOKEN"):
        monkeypatch.setattr(settings, "COMMERCE_INTERNAL_TOKEN", COMMERCE_TOKEN)
    monkeypatch.setattr(settings, "COMMERCE_IDENTITY_URL", "http://identity.test")
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'owner.db'}")
    async with engine.begin() as db:
        await db.run_sync(models.Base.metadata.create_all)
        if (ROOT / "MAPstore/identity/audit.py").is_file():
            audit = importlib.import_module("MAPstore.identity.audit")
            await db.run_sync(audit.AuditBase.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as db:
        db.add_all([
            models.Tenant(id="manager-home", name="Manager", slug="manager-home"),
            models.Tenant(id="seller", name="Seller", slug="seller"),
            models.Tenant(id="platform", name="Platform", slug="platform", commerce_kind="self_operated"),
            models.User(id="manager", email="manager@example.com", display_name="Manager", is_commerce_admin=True),
            models.User(id="merchant", email="merchant@example.com", display_name="Merchant"),
            models.User(id="self", email="self@example.com", display_name="Operator", password_hash="never-return-this-hash"),
            models.User(id="candidate", email="candidate@example.com", display_name="Candidate"),
            models.User(id="disabled", email="disabled@example.com", disabled_at=datetime.now(timezone.utc)),
        ])
        await db.flush()
        db.add_all([
            models.TenantMember(id="m-manager", tenant_id="manager-home", user_id="manager", role="admin"),
            models.TenantMember(id="m-merchant", tenant_id="seller", user_id="merchant", role="owner"),
            models.TenantMember(id="m-self", tenant_id="platform", user_id="self", role="admin"),
            models.TenantMember(id="m-self-seller", tenant_id="seller", user_id="self", role="owner"),
            models.TenantMember(id="m-candidate", tenant_id="seller", user_id="candidate", role="member"),
            models.TenantMember(id="m-disabled", tenant_id="seller", user_id="disabled", role="owner"),
            models.OAuthIdentity(id="oauth-self", user_id="self", provider="google",
                                 provider_user_id="never-return-oauth-subject", email="self@example.com"),
        ])
        await db.commit()
    from MAPstore.identity.app import create_app
    from MAPstore.identity.tokens import issue_access
    tokens = {
        "manager": issue_access("manager", "manager-home", "admin", commerce_admin=True),
        "merchant": issue_access("merchant", "seller", "owner"),
        "self": issue_access("self", "platform", "admin"),
    }
    app = create_app(factory)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                  base_url="http://identity.test") as client:
        yield client, factory, engine, tokens
    await engine.dispose()


def _internal():
    return {"X-Internal-Token": COMMERCE_TOKEN}


def _bearer(tokens, user="manager"):
    return {"Authorization": "Bearer " + tokens[user]}


@pytest.mark.parametrize("token", [None, "", LEGACY_TOKEN, "thor-internal-credential"])
async def test_internal_owner_rejects_missing_legacy_and_other_app_credentials(owner_api, token):
    client, *_ = owner_api
    headers = {} if token is None else {"X-Internal-Token": token}
    response = await client.get("/internal/identity/users/manager", headers=headers)
    assert response.status_code == 403


async def test_user_brief_is_a_bounded_commerce_fact_with_disabled_state(owner_api):
    client, *_ = owner_api
    response = await client.get("/internal/identity/users/self", headers=_internal())
    assert response.status_code == 200, response.text
    assert response.json() == dict(id="self", email="self@example.com", display_name="Operator",
                                   is_commerce_admin=False, exists=True, disabled=False)
    disabled = await client.get("/internal/identity/users/disabled", headers=_internal())
    assert disabled.json()["disabled"] is True
    missing = await client.get("/internal/identity/users/missing", headers=_internal())
    assert missing.json() == dict(id="missing", email="", display_name="",
                                  is_commerce_admin=False, exists=False, disabled=False)
    assert response.headers["cache-control"] == "no-store"
    assert "hash" not in response.text and "oauth" not in response.text


async def test_platform_tenant_and_tenant_brief_are_read_only_and_explicit(owner_api):
    client, factory, _engine, _tokens = owner_api
    response = await client.get("/internal/identity/tenant", headers=_internal())
    assert response.status_code == 200, response.text
    assert response.json() == {"tenant_id": "platform"}
    brief = await client.get("/internal/identity/tenants/seller", headers=_internal())
    assert brief.json() == dict(id="seller", name="Seller", slug="seller",
                                commerce_kind="merchant", exists=True)
    missing = await client.get("/internal/identity/tenants/missing", headers=_internal())
    assert missing.json() == dict(id="missing", name="", slug="", commerce_kind="", exists=False)
    async with factory() as db:
        await db.delete(await db.get(models.Tenant, "platform"))
        await db.commit()
    unavailable = await client.get("/internal/identity/tenant", headers=_internal())
    assert unavailable.status_code == 503
    async with factory() as db:
        assert await db.scalar(select(models.Tenant.id).where(models.Tenant.slug == "platform")) is None


async def test_erp_owner_facts_require_live_tenant_membership_and_preserve_scope(owner_api):
    client, *_ = owner_api
    async def fetch(user, tenant, enforce_scope=True):
        return await client.get("/internal/identity/erp-identity", headers=_internal(),
                                params=dict(user_id=user, tenant_id=tenant, enforce_scope=enforce_scope))
    response = await fetch("self", "platform")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["user_id"] == "self" and body["tenant_id"] == "platform"
    assert body["account_type"] == "self_operated" and body["store_access"] is True
    assert body["role"] == "admin" and body["is_commerce_admin"] is False
    assert [tenant["id"] for tenant in body["tenants"]] == ["platform"]
    assert (await fetch("self", "seller")).status_code == 403
    soft = await fetch("self", "seller", False)
    assert soft.status_code == 200 and soft.json()["store_access"] is False
    assert (await fetch("disabled", "seller", False)).status_code == 403
    assert (await fetch("merchant", "platform", False)).status_code == 403
    manager = await fetch("manager", "manager-home")
    assert manager.json()["account_type"] == "platform_manager"
    assert manager.json()["tenants"] == [] and manager.json()["store_access"] is False
    assert (await fetch("manager", "seller", False)).status_code == 403


async def test_member_facts_are_tenant_scoped_and_report_disabled_user(owner_api):
    client, *_ = owner_api
    response = await client.get("/internal/identity/tenants/seller/members/disabled", headers=_internal())
    assert response.status_code == 200, response.text
    assert response.json() == dict(id="m-disabled", tenant_id="seller", user_id="disabled",
                                   role="owner", commerce_kind="merchant", exists=True,
                                   disabled=True, is_commerce_admin=False)
    missing = await client.get("/internal/identity/tenants/platform/members/merchant", headers=_internal())
    assert missing.json()["exists"] is False and missing.json()["role"] == ""


async def test_owner_client_uses_commerce_credentials_and_real_owner_contracts(owner_api):
    client, *_ = owner_api
    module = importlib.import_module("MAPstore.runtime.identity_client")
    assert hasattr(module, "commerce_identity_owner_client"), "Commerce needs an identity owner client"
    owner = module.CommerceIdentityOwnerClient(client=client)
    assert await owner.platform_tenant_id() == "platform"
    assert (await owner.tenant_brief("seller"))["commerce_kind"] == "merchant"
    assert (await owner.user_brief("manager"))["is_commerce_admin"] is True
    assert (await owner.erp_identity("self", "platform"))["store_access"] is True
    with pytest.raises(HTTPException) as rejected:
        await owner.erp_identity("merchant", "platform")
    assert rejected.value.status_code == 403


@pytest.mark.parametrize("payload", [
    dict(id="u", email="", display_name="", is_commerce_admin="false", exists=True, disabled=False),
    dict(id="other", email="", display_name="", is_commerce_admin=False, exists=True, disabled=False),
    dict(id="u", email="", display_name="", is_commerce_admin=False, exists=True, disabled=False, password_hash="secret"),
])
async def test_owner_client_rejects_invalid_or_secret_bearing_dtos(owner_api, payload):
    _client, *_ = owner_api
    module = importlib.import_module("MAPstore.runtime.identity_client")
    assert hasattr(module, "CommerceIdentityOwnerClient")
    async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda _request: httpx.Response(200, json=payload))) as client:
        with pytest.raises(HTTPException) as rejected:
            await module.CommerceIdentityOwnerClient(client=client).user_brief("u")
    assert rejected.value.status_code == 503
    assert "secret" not in str(rejected.value.detail)


async def test_internal_auth_configuration_missing_fails_closed(owner_api, monkeypatch):
    client, *_ = owner_api
    from MAPstore.core.config import settings
    assert hasattr(settings, "COMMERCE_INTERNAL_TOKEN")
    monkeypatch.setattr(settings, "COMMERCE_INTERNAL_TOKEN", "")
    monkeypatch.delenv("COMMERCE_INTERNAL_TOKEN")
    response = await client.get("/internal/identity/users/manager", headers=_internal())
    assert response.status_code == 503


@pytest.mark.parametrize("headers_kind", ["missing", "internal", "merchant", "self"])
async def test_identity_management_requires_current_commerce_admin_bearer(owner_api, headers_kind):
    client, _factory, _engine, tokens = owner_api
    headers = {} if headers_kind == "missing" else _internal() if headers_kind == "internal" else _bearer(tokens, headers_kind)
    response = await client.get("/v1/platform/users", headers=headers)
    assert response.status_code == (401 if headers_kind in {"missing", "internal"} else 403)


async def test_self_store_creation_and_member_management_use_atomic_owner_audit(owner_api):
    client, factory, _engine, tokens = owner_api
    headers = _bearer(tokens)
    created = await client.post("/v1/platform/self-operated-stores", headers=headers, json={
        "name": "Second Store", "slug": "second-store", "operator_user_id": "candidate", "role": "owner"})
    assert created.status_code == 201, created.text
    tenant_id = created.json()["tenant_id"]
    assert created.json()["commerce_kind"] == "self_operated"
    grant = await client.post(f"/v1/platform/tenants/{tenant_id}/self-operated-members/self",
                              headers=headers, json={"role": "admin"})
    assert grant.status_code == 200, grant.text
    assert grant.json()["role"] == "admin"
    update = await client.post(f"/v1/platform/tenants/{tenant_id}/self-operated-members/self",
                               headers=headers, json={"role": "member"})
    assert update.status_code == 200 and update.json()["role"] == "member"
    revoked = await client.delete(f"/v1/platform/tenants/{tenant_id}/self-operated-members/self", headers=headers)
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["revoked"] is True
    audit = importlib.import_module("MAPstore.identity.audit")
    async with factory() as db:
        entries = (await db.scalars(select(audit.IdentityAdminAudit))).all()
        assert len(entries) == 4
        assert all(entry.actor_user_id == "manager" for entry in entries)
        assert entries[0].action == "self_operated_store.create"
        assert entries[0].details["member_id"] == await db.scalar(select(models.TenantMember.id).where(
            models.TenantMember.tenant_id == tenant_id, models.TenantMember.user_id == "candidate"))
        assert all("password" not in str(entry.details) and "token" not in str(entry.details) for entry in entries)
        assert await db.scalar(select(models.TenantMember.id).where(
            models.TenantMember.tenant_id == tenant_id, models.TenantMember.user_id == "self")) is None
    users = await client.get("/v1/platform/users", headers=headers)
    assert users.status_code == 200
    assert "password_hash" not in users.text and "oauth" not in users.text
    assert "is_platform_admin" not in users.text
    tenants = await client.get("/v1/platform/tenants", headers=headers)
    assert {row["id"] for row in tenants.json()} >= {tenant_id, "platform", "seller"}


@pytest.mark.parametrize("operator", ["manager", "disabled", "missing"])
async def test_self_store_rejects_admin_disabled_and_missing_operators(owner_api, operator):
    client, factory, _engine, tokens = owner_api
    response = await client.post("/v1/platform/self-operated-stores", headers=_bearer(tokens), json={
        "name": "Invalid Store", "slug": "invalid-store", "operator_user_id": operator})
    assert response.status_code == (404 if operator == "missing" else 409)
    async with factory() as db:
        assert await db.scalar(select(models.Tenant.id).where(models.Tenant.slug == "invalid-store")) is None


async def test_member_grants_reject_merchant_tenants_and_invalid_roles(owner_api):
    client, *_rest, tokens = owner_api
    response = await client.post("/v1/platform/tenants/seller/self-operated-members/candidate",
                                 headers=_bearer(tokens), json={"role": "owner"})
    assert response.status_code == 409
    response = await client.post("/v1/platform/tenants/platform/self-operated-members/candidate",
                                 headers=_bearer(tokens), json={"role": "platform_manager"})
    assert response.status_code == 422


async def test_admin_disable_grants_and_revocation_are_live_and_audited(owner_api):
    client, factory, _engine, tokens = owner_api
    headers = _bearer(tokens)
    disabled = await client.post("/v1/platform/users/merchant/disable", headers=headers)
    assert disabled.status_code == 200, disabled.text
    assert (await client.get("/v1/auth/validate", headers=_bearer(tokens, "merchant"))).status_code == 403
    enabled = await client.post("/v1/platform/users/merchant/enable", headers=headers)
    assert enabled.status_code == 200
    assert (await client.get("/v1/auth/validate", headers=_bearer(tokens, "merchant"))).status_code == 200
    granted = await client.put("/v1/platform/users/merchant/commerce-admin", headers=headers, json={"grant": True})
    assert granted.status_code == 200
    stale = await client.get("/v1/platform/users", headers=_bearer(tokens, "merchant"))
    assert stale.status_code == 401
    revoked = await client.put("/v1/platform/users/merchant/commerce-admin", headers=headers, json={"grant": False})
    assert revoked.status_code == 200
    async with factory() as db:
        manager = await db.get(models.User, "manager")
        manager.is_commerce_admin = False
        await db.commit()
    assert (await client.get("/v1/platform/users", headers=headers)).status_code == 401


async def test_management_cannot_disable_or_demote_its_own_actor(owner_api):
    client, *_rest, tokens = owner_api
    assert (await client.post("/v1/platform/users/manager/disable", headers=_bearer(tokens))).status_code == 400
    assert (await client.put("/v1/platform/users/manager/commerce-admin", headers=_bearer(tokens),
                             json={"grant": False})).status_code == 400


async def test_admin_actor_requires_a_live_tenant_as_well_as_membership(owner_api):
    client, factory, _engine, tokens = owner_api
    async with factory() as db:
        await db.delete(await db.get(models.Tenant, "manager-home"))
        await db.commit()
    response = await client.get("/v1/platform/users", headers=_bearer(tokens))
    assert response.status_code == 403


async def test_disabled_manager_cannot_use_an_existing_bearer(owner_api):
    client, factory, _engine, tokens = owner_api
    async with factory() as db:
        manager = await db.get(models.User, "manager")
        manager.disabled_at = datetime.now(timezone.utc)
        await db.commit()
    response = await client.get("/v1/platform/tenants", headers=_bearer(tokens))
    assert response.status_code == 403


@pytest.mark.parametrize("mutation", ["disable", "admin", "grant", "revoke"])
async def test_every_identity_mutation_rolls_back_when_its_audit_fails(owner_api, mutation):
    client, factory, engine, tokens = owner_api
    async with engine.begin() as db:
        await db.execute(text("CREATE TRIGGER reject_identity_audit BEFORE INSERT ON identity_admin_audit "
                              "BEGIN SELECT RAISE(ABORT, 'audit unavailable'); END"))
    headers = _bearer(tokens)
    if mutation == "disable":
        response = await client.post("/v1/platform/users/merchant/disable", headers=headers)
    elif mutation == "admin":
        response = await client.put("/v1/platform/users/merchant/commerce-admin", headers=headers, json={"grant": True})
    elif mutation == "grant":
        response = await client.post("/v1/platform/tenants/platform/self-operated-members/self",
                                     headers=headers, json={"role": "owner"})
    else:
        response = await client.delete("/v1/platform/tenants/platform/self-operated-members/self", headers=headers)
    assert response.status_code == 503, response.text
    async with factory() as db:
        user = await db.get(models.User, "merchant")
        assert user.disabled_at is None and user.is_commerce_admin is False
        member = await db.get(models.TenantMember, "m-self")
        assert member is not None and member.role == "admin"


async def test_legacy_admin_path_grants_only_commerce_authority(owner_api):
    client, *_rest, tokens = owner_api
    response = await client.put("/v1/platform/users/merchant/platform-admin", headers=_bearer(tokens),
                                json={"grant": True})
    assert response.status_code == 200, response.text
    assert response.json()["is_commerce_admin"] is True
    assert "is_platform_admin" not in response.text


async def test_duplicate_internal_headers_and_connector_identity_are_rejected(owner_api):
    client, *_ = owner_api
    for headers in [[("X-Internal-Token", COMMERCE_TOKEN), ("X-Internal-Token", COMMERCE_TOKEN)],
                    {**_internal(), "X-Service-Identity": "thor-agent"}]:
        response = await client.get("/internal/identity/users/manager", headers=headers)
        assert response.status_code == 403


async def test_audit_failure_rolls_back_the_self_store_and_membership(owner_api):
    client, factory, engine, tokens = owner_api
    assert (ROOT / "MAPstore/identity/audit.py").is_file(), "identity management needs its own atomic audit"
    async with engine.begin() as db:
        await db.execute(text("CREATE TRIGGER reject_identity_audit BEFORE INSERT ON identity_admin_audit "
                              "BEGIN SELECT RAISE(ABORT, 'audit unavailable'); END"))
    response = await client.post("/v1/platform/self-operated-stores", headers=_bearer(tokens), json={
        "name": "Rollback Store", "slug": "rollback-store", "operator_user_id": "candidate"})
    assert response.status_code == 503, response.text
    async with factory() as db:
        assert await db.scalar(select(models.Tenant.id).where(models.Tenant.slug == "rollback-store")) is None
        assert (await db.scalars(select(models.TenantMember).where(models.TenantMember.user_id == "candidate"))).all()[0].tenant_id == "seller"


def test_identity_image_copies_commerce_credential_helper_without_thor():
    source = (ROOT / "MAPstore/identity/Dockerfile").read_text()
    assert "MAPstore/core/service_credentials.py" in source
    assert "thor/" not in source and "thor.core" not in source


def test_identity_image_declares_sqlite_driver_for_its_migration_tool():
    requirements = (ROOT / "MAPstore/identity/requirements.txt").read_text()
    assert any(line.startswith("aiosqlite==") for line in requirements.splitlines())
