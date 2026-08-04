"""平台管理 API：仅平台管理员跨租户读写。"""
from sqlalchemy import select

from app.domain.models import Run, RunStatus, Session, User, Workspace


async def _register(client, email, tenant_name):
    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register",
                      json={**cred, "tenant_name": tenant_name})
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return cred, tok, {"Authorization": f"Bearer {tok}"}


async def _make_platform_admin(client, db_session):
    cred, tok, h = await _register(client, "boss@x.com", "boss-tenant")
    user = await db_session.scalar(select(User).where(User.email == cred["email"]))
    user.is_platform_admin = True
    await db_session.commit()
    # padm 在签发时写入 JWT，需要重新登录
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


async def test_overview_requires_platform_admin(client):
    _, _, h = await _register(client, "member@x.com", "member-tenant")
    r = await client.get("/v1/platform/overview", headers=h)
    assert r.status_code == 403


async def test_overview_counts_all_tenants(client, db_session):
    await _register(client, "a@x.com", "tenant-a")
    await _register(client, "b@x.com", "tenant-b")
    h = await _make_platform_admin(client, db_session)

    r = await client.get("/v1/platform/overview", headers=h)
    assert r.status_code == 200
    d = r.json()
    assert d["tenants"] == 3  # a + b + boss-tenant
    assert d["users"] == 3
    assert d["disabled_users"] == 0


async def test_list_tenants_and_set_plan(client, db_session):
    await _register(client, "t1@x.com", "tenant-one")
    h = await _make_platform_admin(client, db_session)

    tenants = (await client.get("/v1/platform/tenants", headers=h)).json()
    assert len(tenants) == 2
    target = next(t for t in tenants if t["slug"] == "tenant-one")
    assert target["paused"] is False

    r = await client.put(f"/v1/platform/tenants/{target['id']}/plan",
                         headers=h, json={"plan": "enterprise"})
    assert r.status_code == 200
    tenants = (await client.get("/v1/platform/tenants", headers=h)).json()
    assert next(t for t in tenants if t["id"] == target["id"])["plan"] == "enterprise"


async def test_pause_and_resume_tenant(client, db_session):
    await _register(client, "p1@x.com", "pause-me")
    h = await _make_platform_admin(client, db_session)
    tenants = (await client.get("/v1/platform/tenants", headers=h)).json()
    tid = next(t for t in tenants if t["slug"] == "pause-me")["id"]

    r = await client.post(f"/v1/platform/tenants/{tid}/pause",
                          headers=h, json={"reason": "abuse"})
    assert r.status_code == 202
    t = next(t for t in (await client.get(
        "/v1/platform/tenants", headers=h)).json() if t["id"] == tid)
    assert t["paused"] is True
    assert t["pause_info"]["reason"] == "abuse"

    r = await client.post(f"/v1/platform/tenants/{tid}/resume", headers=h)
    assert r.status_code == 202
    assert r.json()["runs_requeued"] == 0

    # 未暂停时再恢复 → 409
    r = await client.post(f"/v1/platform/tenants/{tid}/resume", headers=h)
    assert r.status_code == 409


async def test_disable_user_blocks_login(client, db_session):
    cred_victim, _, _ = await _register(client, "victim@x.com", "victim-tenant")
    h = await _make_platform_admin(client, db_session)

    users = (await client.get("/v1/platform/users", headers=h)).json()
    victim = next(u for u in users if u["email"] == "victim@x.com")
    assert victim["disabled"] is False

    assert (await client.post(f"/v1/platform/users/{victim['id']}/disable",
                              headers=h)).status_code == 200
    # 被禁用后无法登录
    r = await client.post("/v1/auth/login", json=cred_victim)
    assert r.status_code == 403
    assert "disabled" in r.json()["detail"]

    # 启用后恢复登录
    assert (await client.post(f"/v1/platform/users/{victim['id']}/enable",
                              headers=h)).status_code == 200
    r = await client.post("/v1/auth/login", json=cred_victim)
    assert r.status_code == 200


async def test_cannot_disable_or_revoke_self(client, db_session):
    h = await _make_platform_admin(client, db_session)
    users = (await client.get("/v1/platform/users", headers=h)).json()
    me = next(u for u in users if u["is_platform_admin"])
    assert (await client.post(f"/v1/platform/users/{me['id']}/disable",
                              headers=h)).status_code == 400
    assert (await client.put(f"/v1/platform/users/{me['id']}/platform-admin",
                             headers=h, json={"grant": False})).status_code == 400


async def test_grant_platform_admin(client, db_session):
    await _register(client, "rookie@x.com", "rookie-tenant")
    h = await _make_platform_admin(client, db_session)
    users = (await client.get("/v1/platform/users", headers=h)).json()
    rookie = next(u for u in users if u["email"] == "rookie@x.com")

    assert (await client.put(f"/v1/platform/users/{rookie['id']}/platform-admin",
                             headers=h, json={"grant": True})).status_code == 200
    users = (await client.get("/v1/platform/users", headers=h)).json()
    assert next(u for u in users if u["id"] == rookie["id"])["is_platform_admin"]


async def test_cross_tenant_runs_and_incidents(client, db_session):
    await _register(client, "r1@x.com", "runs-tenant")
    h = await _make_platform_admin(client, db_session)

    tenants = (await client.get("/v1/platform/tenants", headers=h)).json()
    tid = next(t for t in tenants if t["slug"] == "runs-tenant")["id"]
    ws = Workspace(tenant_id=tid, name="ws")
    db_session.add(ws)
    await db_session.flush()
    sess = Session(tenant_id=tid, workspace_id=ws.id, user_id="u1")
    db_session.add(sess)
    await db_session.flush()
    db_session.add(Run(tenant_id=tid, session_id=sess.id,
                       user_id="u1", status=RunStatus.completed))
    await db_session.commit()

    runs = (await client.get("/v1/platform/runs", headers=h)).json()
    assert any(r["tenant_id"] == tid for r in runs)
    # 按租户过滤
    filtered = (await client.get(
        f"/v1/platform/runs?tenant_id={tid}", headers=h)).json()
    assert all(r["tenant_id"] == tid for r in filtered)

    incidents = (await client.get("/v1/platform/incidents", headers=h)).json()
    assert isinstance(incidents, list)
