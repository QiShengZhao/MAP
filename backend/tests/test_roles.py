"""批次 D · D5 细粒度权限与 agent 服务账号。"""
import hashlib

import pytest
from sqlalchemy import select

from thor_platform.config import settings
from thor.api.deps import AuthContext
from thor.domain.d5_roles import AgentServiceAccount, ROLE_FINANCE, ROLE_OPERATIONS, ROLE_SUPPORT, ROLE_WAREHOUSE, TENANT_ROLES
from MAPstore.backend.domain.erp_models import ErpAuditEvent
from thor.domain.models import TenantMember, User
from MAPstore.services.shop_erp.audit import record_audit

pytestmark = pytest.mark.asyncio

TENANT = "tenant-d5"


def _auth(role="admin", actor_kind="user"):
    return AuthContext(user_id="u1", tenant_id=TENANT, role=role,
                       actor_kind=actor_kind)


async def test_new_roles_are_valid():
    assert ROLE_OPERATIONS in TENANT_ROLES
    assert ROLE_SUPPORT in TENANT_ROLES
    assert ROLE_FINANCE in TENANT_ROLES
    assert ROLE_WAREHOUSE in TENANT_ROLES
    assert "owner" in TENANT_ROLES
    assert "admin" in TENANT_ROLES


async def test_record_audit_distinguishes_actor_kind(db_session):
    record_audit(db_session, _auth(actor_kind="agent"), action="ship",
                 entity_type="order", entity_id="o1")
    record_audit(db_session, _auth(actor_kind="user"), action="ship",
                 entity_type="order", entity_id="o2")
    await db_session.flush()
    rows = (await db_session.scalars(select(ErpAuditEvent).order_by(
        ErpAuditEvent.created_at))).all()
    assert {r.actor_kind for r in rows} == {"user", "agent"}


async def test_agent_account_stores_only_hash_and_mask(db_session):
    plain = "map_agent_secret_token_1234"
    row = AgentServiceAccount(
        tenant_id=TENANT, name="shipping-bot",
        token_hash=hashlib.sha256(plain.encode()).hexdigest(),
        token_masked="map_agent_...1234", role=ROLE_OPERATIONS)
    db_session.add(row)
    await db_session.flush()
    assert row.token_hash != plain
    assert plain not in row.token_masked
    assert row.token_hash == hashlib.sha256(plain.encode()).hexdigest()


async def test_agent_account_crud_via_http(client):
    reg = (await client.post("/v1/auth/register", json={
        "email": "d5owner@x.com", "password": "Str0ng!Passw0rd",
        "tenant_name": "d5acme"})).json()
    tok = (await client.post("/v1/auth/login", json={
        "email": "d5owner@x.com",
        "password": "Str0ng!Passw0rd"})).json()["access_token"]
    h = {"Authorization": f"Bearer {tok}"}

    r = await client.post("/v1/admin/agent-accounts", headers=h, json={
        "name": "shipbot", "role": "operations", "scopes": ["order.read"]})
    assert r.status_code == 200
    created = r.json()
    assert created["token"].startswith("map_agent_")
    assert created["token_masked"].startswith("map_agent_")

    listed = (await client.get("/v1/admin/agent-accounts",
                               headers=h)).json()
    assert len(listed) == 1
    assert "token" not in listed[0]
    assert listed[0]["name"] == "shipbot"

    # Commerce MCP services resolve only an account ID over their internal
    # boundary; the reusable creation token is never returned from it.
    resolved = await client.post("/internal/agent/resolve", headers={
        "X-Internal-Token": settings.INTERNAL_TOKEN,
        "X-Agent-Account-Id": created["id"],
    })
    assert resolved.status_code == 200
    assert resolved.json() == {
        "id": created["id"], "tenant_id": reg["tenant_id"],
        "role": "operations", "scopes": ["order.read"],
    }

    acct_id = created["id"]
    r = await client.patch(f"/v1/admin/agent-accounts/{acct_id}", headers=h,
                           json={"active": False})
    assert r.status_code == 200
    assert r.json()["active"] is False
    revoked = await client.post("/internal/agent/resolve", headers={
        "X-Internal-Token": settings.INTERNAL_TOKEN,
        "X-Agent-Account-Id": acct_id,
    })
    assert revoked.status_code == 401


async def test_set_role_validates_against_known_roles(client, db_session):
    reg = (await client.post("/v1/auth/register", json={
        "email": "d5role@x.com", "password": "Str0ng!Passw0rd",
        "tenant_name": "d5role"})).json()
    tok = (await client.post("/v1/auth/login", json={
        "email": "d5role@x.com",
        "password": "Str0ng!Passw0rd"})).json()["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    tid = reg["tenant_id"]

    second = User(id="user-second", email="second@x.com", display_name="s")
    db_session.add(second)
    db_session.add(TenantMember(tenant_id=tid, user_id="user-second",
                                role="member"))
    await db_session.commit()

    r = await client.put("/v1/admin/members/user-second/role", headers=h,
                         json={"role": "not-a-role"})
    assert r.status_code == 422

    r = await client.put("/v1/admin/members/user-second/role", headers=h,
                         json={"role": "support"})
    assert r.status_code == 200
    member = (await db_session.scalar(select(TenantMember).where(
        TenantMember.tenant_id == tid,
        TenantMember.user_id == "user-second")))
    assert member.role == "support"
