"""Thor keeps its tenant/Agent operations without owning a Commerce store."""
import ast
import importlib
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import fakeredis.aioredis
import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from thor.core.db_base import Base
from thor.domain import models


def test_runtime_metadata_has_no_commerce_authority():
    assert not hasattr(models, "SellerShop")
    assert "seller_shops" not in Base.metadata.tables
    tenant = models.Tenant.__table__
    assert "commerce_kind" not in tenant.c
    assert "ck_tenants_commerce_kind" not in {c.name for c in tenant.constraints}
    assert "ix_tenants_commerce_kind" not in {i.name for i in tenant.indexes}
    assert {"tenants", "users", "tenant_members", "runs", "usage_records"} <= set(Base.metadata.tables)


def test_runtime_owner_registry_has_no_shop_table():
    from thor.core.db_bindings import TABLE_DB, db_of
    assert "seller_shops" not in TABLE_DB
    with pytest.raises(ValueError, match="not Thor-owned"):
        db_of("seller_shops")


@pytest.mark.parametrize("module,forbidden,preserved", [
    ("routes_auth", {"/v1/auth/erp-identity", "/v1/auth/erp-session"},
     {"/v1/auth/register", "/v1/auth/tenants", "/v1/auth/switch-tenant"}),
    ("routes_platform", {"/v1/platform/self-operated-stores",
     "/v1/platform/tenants/{tenant_id}/commerce-kind",
     "/v1/platform/tenants/{tenant_id}/self-operated-members/{user_id}",
     "/v1/platform/audit"},
     {"/v1/platform/overview", "/v1/platform/users", "/v1/platform/runs", "/v1/platform/tenants"}),
    ("routes_internal", {"/internal/platform/tenant", "/internal/platform/erp-identity",
     "/internal/platform/shops", "/internal/platform/shops/apply",
     "/internal/platform/shops/ensure-platform", "/internal/platform/shops/{slug}",
     "/internal/platform/shops/by-tenant/{tenant_id}"},
     {"/internal/agent/resolve", "/internal/platform/users/{user_id}",
      "/internal/platform/usage-records", "/internal/artifacts"}),
    ("routes_platform_ops", {"/v1/platform/commerce-health"},
     {"/v1/platform/server-health", "/v1/platform/observability/pipelines",
      "/v1/platform/token-usage", "/v1/platform/api-keys"}),
])
def test_route_ownership(module, forbidden, preserved):
    router = importlib.import_module("thor.platform.api." + module).router
    paths = {route.path for route in router.routes}
    assert not paths.intersection(forbidden)
    assert preserved <= paths


def test_thor_startup_no_longer_seeds_a_self_store():
    source = (Path(__file__).resolve().parents[1] / "platform/main.py").read_text()
    tree = ast.parse(source)
    assert not any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                   and n.name == "bootstrap_platform_tenant" for n in ast.walk(tree))
    assert "commerce_kind" not in source
    assert "bootstrap_platform_admins" in source
    assert not any(isinstance(n, ast.Constant) and n.value == "/orders"
                   for n in ast.walk(tree))


def test_thor_erp_identity_authority_is_retired():
    path = Path(__file__).resolve().parents[1] / "security/erp_identity.py"
    assert not path.exists(), "ERP identity belongs exclusively to Commerce"


@pytest.fixture
async def thor_session(monkeypatch):
    from thor.platform.api import routes_auth, routes_platform, routes_platform_ops
    from thor.data.analytics.data_api import data_api

    async def forbid_aggregate(*args, **kwargs):
        raise AssertionError("Thor overview must not request external aggregates")

    monkeypatch.setattr(data_api, "query_async", forbid_aggregate)
    monkeypatch.setattr(routes_platform.settings, "ANALYTICS_PG_FALLBACK_ENABLED", False)
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    tables = [models.Tenant.__table__, models.User.__table__, models.TenantMember.__table__,
              models.TenantPolicy.__table__, models.Workspace.__table__,
              models.Session.__table__, models.Run.__table__,
              models.UsageRecord.__table__, models.BillingAccount.__table__]
    async with engine.begin() as connection:
        await connection.run_sync(lambda conn: Base.metadata.create_all(conn, tables=tables))
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)

    async def get_redis():
        return redis

    monkeypatch.setattr(routes_platform, "get_redis", get_redis)
    monkeypatch.setattr(routes_platform_ops, "get_redis", get_redis)
    async with AsyncSession(engine, expire_on_commit=False) as session:
        @asynccontextmanager
        async def session_factory():
            yield session

        monkeypatch.setattr(routes_auth.db_mod, "session_factory", session_factory)
        session.add_all([
            models.User(id="user-1", email="agent-owner@example.test"),
            models.Tenant(id="tenant-1", name="Thor first", slug="thor-first"),
            models.Tenant(id="tenant-2", name="Thor second", slug="thor-second"),
        ])
        await session.flush()
        session.add_all([
            models.TenantMember(tenant_id="tenant-1", user_id="user-1", role="owner"),
            models.TenantMember(tenant_id="tenant-2", user_id="user-1", role="member"),
            models.UsageRecord(tenant_id="tenant-2", run_id="run-1", kind="tokens", quantity=17),
            models.BillingAccount(tenant_id="tenant-2", tokens_used=17),
        ])
        await session.commit()
        await redis.set("risk:paused:tenant-2", '{"reason":"test"}')
        yield session
    await redis.aclose()
    await engine.dispose()


async def test_switch_tenant_uses_thor_membership_without_erp_classifier(thor_session):
    from thor.platform.api import routes_auth
    from thor.security.jwt_keys import verify
    result = await routes_auth.switch_tenant(
        routes_auth.SwitchTenantIn(tenant_id="tenant-2"),
        auth=SimpleNamespace(user_id="user-1", tenant_id="tenant-1"))
    assert result["tenant_id"] == "tenant-2"
    claims = verify(result["access_token"])
    assert claims["tid"] == "tenant-2"
    assert claims["role"] == "member"
    assert not claims.get("padm")


@pytest.mark.parametrize("case", ["not-member", "disabled"])
async def test_switch_tenant_still_rejects_unavailable_memberships(thor_session, case):
    from thor.platform.api import routes_auth
    if case == "disabled":
        user = await thor_session.get(models.User, "user-1")
        user.disabled_at = datetime.utcnow()
        await thor_session.commit()
    with pytest.raises(HTTPException) as error:
        await routes_auth.switch_tenant(
            routes_auth.SwitchTenantIn(tenant_id="unknown" if case == "not-member" else "tenant-2"),
            auth=SimpleNamespace(user_id="user-1", tenant_id="tenant-1"))
    assert error.value.status_code == 403


async def test_generic_tenant_creation_and_platform_lists_have_no_commerce_projection(thor_session):
    from thor.platform.api import routes_auth, routes_platform
    result = await routes_auth.create_tenant(
        routes_auth.CreateTenantReq(name="Thor third", slug="thor-third"),
        auth=SimpleNamespace(user_id="user-1"))
    assert await thor_session.get(models.Tenant, result["tenant_id"]) is not None
    tenants = await routes_platform.list_tenants(db=thor_session)
    assert len(tenants) == 3
    assert all("commerce_kind" not in tenant for tenant in tenants)
    users = await routes_platform.list_users(db=thor_session)
    assert all("commerce_kind" not in membership for user in users for membership in user["tenants"])


async def test_overview_uses_only_thor_counters(thor_session):
    from thor.platform.api import routes_platform
    result = await routes_platform.overview(
        auth=SimpleNamespace(tenant_id="tenant-1"), db=thor_session)
    assert result == {"tenants": 2, "users": 1, "disabled_users": 0,
                      "active_runs": 0, "total_runs": 0, "agent_active_runs": 0,
                      "agent_total_runs": 0, "total_tokens": 17, "paused_tenants": 1}


async def test_token_usage_preserves_thor_metrics_without_store_classification(thor_session):
    from thor.platform.api import routes_platform_ops
    result = await routes_platform_ops.token_usage(db=thor_session)
    assert result["tenants_total_tokens_used"] == 17
    assert result["rows"][0]["type"] == "tenant"
