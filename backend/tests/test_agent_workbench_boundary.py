"""Agent 工作台后端边界：ERP 商户 API 与平台控制 API。"""
from sqlalchemy import select
from thor.domain.models import User, TenantMember
from thor_platform import db as db_mod


async def _register(client, email, tenant_name):
    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    reg = await client.post("/v1/auth/register", json={**cred, "tenant_name": tenant_name})
    login = await client.post("/v1/auth/login", json=cred)
    tok = login.json()["access_token"]
    return {"email": email, "token": tok,
            "headers": {"Authorization": f"Bearer {tok}"},
            "reg": reg.json()}


async def _make_member(client, db_session, email, tenant_name, role="member"):
    reg = await _register(client, email, tenant_name)
    async with db_mod.SessionLocal() as db:
        user = await db.scalar(select(User).where(User.email == email))
        member = await db.scalar(select(TenantMember).where(
            TenantMember.tenant_id == reg["reg"]["tenant_id"],
            TenantMember.user_id == user.id))
        member.role = role
        await db.commit()
    login = await client.post("/v1/auth/login", json={
        "email": email, "password": "Str0ng!Passw0rd"})
    tok = login.json()["access_token"]
    return {"token": tok, "headers": {"Authorization": f"Bearer {tok}"},
            "reg": reg["reg"]}


async def test_erp_workflow_create_and_list_tenant_scoped(client, db_session):
    owner = await _make_member(client, db_session, "wf-owner@x.com", "wf-owner", "owner")
    other = await _make_member(client, db_session, "wf-other@x.com", "wf-other", "owner")

    r = await client.post("/v1/erp/agent/workflows", headers=owner["headers"], json={
        "name": "owner-wf", "description": "owner flow", "nodes": [{"id": "start", "type": "condition", "name": "start", "expression": "true"}], "edges": [],
        "enabled": True, "on_complete": [],
    })
    assert r.status_code == 201, r.text

    owner_list = (await client.get("/v1/erp/agent/workflows", headers=owner["headers"])).json()
    other_list = (await client.get("/v1/erp/agent/workflows", headers=other["headers"])).json()
    assert len(owner_list) == 1
    assert owner_list[0]["name"] == "owner-wf"
    assert other_list == []


async def test_erp_member_cannot_create_workflow(client, db_session):
    member = await _make_member(client, db_session, "wf-member@x.com", "wf-member", "member")
    r = await client.post("/v1/erp/agent/workflows", headers=member["headers"], json={
        "name": "no", "nodes": [{"id": "start", "type": "condition", "name": "start", "expression": "true"}], "edges": [], "enabled": True, "on_complete": [],
    })
    assert r.status_code == 403


async def test_platform_agent_workflows_require_padm(client, db_session):
    owner = await _make_member(client, db_session, "wf-padm@x.com", "wf-padm", "owner")
    r = await client.get("/v1/platform/agent/workflows", headers=owner["headers"])
    assert r.status_code == 403

async def _padm(client, db_session):
    owner = await _make_member(client, db_session, "wf-padm2@x.com", "wf-padm2", "owner")
    async with db_mod.SessionLocal() as db:
        user = await db.scalar(select(User).where(User.email == "wf-padm2@x.com"))
        user.is_platform_admin = True
        await db.commit()
    login = await client.post("/v1/auth/login", json={
        "email": "wf-padm2@x.com", "password": "Str0ng!Passw0rd"})
    tok = login.json()["access_token"]
    return {"headers": {"Authorization": f"Bearer {tok}"}}


async def test_platform_agent_can_list_and_disable_workflow(client, db_session):
    owner = await _make_member(client, db_session, "wf-ctrl-owner@x.com", "wf-ctrl-owner", "owner")
    padm = await _padm(client, db_session)

    created = (await client.post("/v1/erp/agent/workflows", headers=owner["headers"], json={
        "name": "control-wf",
        "nodes": [{"id": "start", "type": "condition", "name": "start", "expression": "true"}],
        "edges": [], "enabled": True,
        "on_complete": [],
    })).json()

    listed = (await client.get("/v1/platform/agent/workflows", headers=padm["headers"])).json()
    assert any(w["id"] == created["id"] for w in listed)

    r = await client.post(
        f"/v1/platform/agent/workflows/{created['id']}/disable",
        headers=padm["headers"])
    assert r.status_code == 200

    detail = (await client.get("/v1/erp/agent/workflows", headers=owner["headers"])).json()
    assert detail[0]["enabled"] is False

