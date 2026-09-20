"""平台管理 API：仅平台管理员跨租户读写。"""
from sqlalchemy import select
from fastapi.security import HTTPAuthorizationCredentials
from starlette.requests import Request

from MAPstore.backend.domain import erp_models  # noqa: F401  注册 ERP 表（shop-apply 写 erp_audit_events）
from MAPstore.runtime.auth import get_auth as get_shop_auth
from thor.domain.models import (Run, RunStatus, SellerShop, Session, User,
                               Workspace)
from thor.platform.api.routes_platform import _platform_counters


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


async def test_platform_counters_use_one_database_round_trip():
    """跨区 Neon 上的六个平台计数必须合并成一次 SQL 执行。"""
    class _Result:
        def one(self):
            class _Row:
                _mapping = {
                    "tenants": 3,
                    "users": 4,
                    "disabled_users": 1,
                    "active_runs": 2,
                    "total_runs": 7,
                    "total_tokens": 123,
                }
            return _Row()

    class _DB:
        def __init__(self):
            self.calls = 0
            self.statement = None

        async def execute(self, statement):
            self.calls += 1
            self.statement = statement
            return _Result()

    db = _DB()
    assert await _platform_counters(db) == {
        "tenants": 3,
        "users": 4,
        "disabled_users": 1,
        "active_runs": 2,
        "total_runs": 7,
        "total_tokens": 123,
    }
    assert db.calls == 1
    sql = str(db.statement)
    for label in ("tenants", "users", "disabled_users", "active_runs",
                  "total_runs", "total_tokens"):
        assert label in sql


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


async def test_disable_user_immediately_revokes_platform_and_shop_access(
        client, db_session, redis):
    cred_victim, _, victim_h = await _register(
        client, "victim@x.com", "victim-tenant")
    h = await _make_platform_admin(client, db_session)

    users = (await client.get("/v1/platform/users", headers=h)).json()
    victim = next(u for u in users if u["email"] == "victim@x.com")
    assert victim["disabled"] is False
    assert (await client.get("/v1/workspaces", headers=victim_h)).status_code == 200
    assert (await client.get("/v1/erp/products", headers=victim_h)).status_code == 200

    assert (await client.post(f"/v1/platform/users/{victim['id']}/disable",
                              headers=h)).status_code == 200
    assert await redis.exists(f"auth:deny:user:{victim['id']}")
    # The same issued JWT is rejected by both Platform and Shop runtime.
    assert (await client.get("/v1/workspaces", headers=victim_h)).status_code == 403
    assert (await client.get("/v1/erp/products", headers=victim_h)).status_code == 403
    # 被禁用后无法登录
    r = await client.post("/v1/auth/login", json=cred_victim)
    assert r.status_code == 403
    assert "disabled" in r.json()["detail"]

    # 启用后恢复登录
    assert (await client.post(f"/v1/platform/users/{victim['id']}/enable",
                              headers=h)).status_code == 200
    assert not await redis.exists(f"auth:deny:user:{victim['id']}")
    assert (await client.get("/v1/workspaces", headers=victim_h)).status_code == 200
    assert (await client.get("/v1/erp/products", headers=victim_h)).status_code == 200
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


async def test_revoke_platform_admin_immediately_removes_padm_from_shop_runtime(
        client, db_session, redis):
    target_cred, _, _ = await _register(client, "target-admin@x.com", "target")
    target = await db_session.scalar(select(User).where(
        User.email == target_cred["email"]))
    target.is_platform_admin = True
    await db_session.commit()
    target_token = (await client.post("/v1/auth/login", json=target_cred)).json()[
        "access_token"]
    target_h = {"Authorization": f"Bearer {target_token}"}
    assert (await client.get("/v1/platform/users", headers=target_h)).status_code == 200

    actor_h = await _make_platform_admin(client, db_session)
    assert (await client.put(f"/v1/platform/users/{target.id}/platform-admin",
                             headers=actor_h, json={"grant": False})).status_code == 200
    assert await redis.exists(f"auth:deny:padm:{target.id}")
    assert (await client.get("/v1/platform/users", headers=target_h)).status_code == 403

    shop_context = await get_shop_auth(
        Request({"type": "http", "method": "GET", "scheme": "http",
                 "server": ("test", 80), "path": "/", "query_string": b"",
                 "headers": [], "state": {}}),
        HTTPAuthorizationCredentials(scheme="Bearer", credentials=target_token),
    )
    assert shop_context.is_platform_admin is False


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


async def test_reject_shop_keeps_record(client, db_session):
    """拒绝入驻：状态置 rejected 保留记录，商家可重新申请。"""
    cred = {"email": "rej@x.com", "password": "Str0ng!Passw0rd"}
    r = await client.post("/v1/auth/register",
                          json={**cred, "tenant_name": "rej"})
    tid = r.json()["tenant_id"]
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    r = await client.post("/v1/erp/shop-apply", headers=h, json={
        "store_name": "Reject Store", "store_slug": "reject-store"})
    assert r.status_code == 200
    # 平台拒绝
    ah = await _make_platform_admin(client, db_session)
    r = await client.post(f"/v1/platform/shops/{tid}/reject", headers=ah, json={})
    assert r.status_code == 200
    # 记录保留，状态 rejected
    shop = await db_session.scalar(select(SellerShop).where(
        SellerShop.tenant_id == tid))
    assert shop is not None and shop.status == "rejected"
    # 商家可重新申请（同 slug 允许，dup 检查排除本租户）
    r = await client.post("/v1/erp/shop-apply", headers=h, json={
        "store_name": "Reject Store 2", "store_slug": "reject-store"})
    assert r.status_code == 200 and r.json()["status"] == "apply"

async def test_platform_overview_elevates_rls_after_admin_guard(client, db_session, monkeypatch):
    """Tenant authentication context must not scope an authorized global read."""
    from thor_platform import db as db_module
    h = await _make_platform_admin(client, db_session)
    original = db_module.set_service_context
    calls = []
    async def record(db):
        calls.append(db)
        await original(db)
    monkeypatch.setattr(db_module, "set_service_context", record)
    response = await client.get("/v1/platform/overview?by_tenant=1", headers=h)
    assert response.status_code == 200
    assert calls, "platform read must leave the membership-only RLS scope"
    calls.clear()
    _, _, member = await _register(client, "screen-member@x.com", "screen-member")
    calls.clear()
    response = await client.get("/v1/platform/overview", headers=member)
    assert response.status_code == 403
    assert not calls, "non-admin request must never elevate RLS"


async def test_platform_shop_list_elevates_rls_after_admin_guard(client, db_session, monkeypatch):
    from thor_platform import db as db_module
    h = await _make_platform_admin(client, db_session)
    original = db_module.set_service_context
    calls = []
    async def record(db):
        calls.append(db)
        await original(db)
    monkeypatch.setattr(db_module, "set_service_context", record)
    response = await client.get("/v1/platform/shops", headers=h)
    assert response.status_code == 200
    assert calls
    _, _, member = await _register(client, "screen-shop-member@x.com", "screen-shop-member")
    calls.clear()
    response = await client.get("/v1/platform/shops", headers=member)
    assert response.status_code == 403
    assert not calls
