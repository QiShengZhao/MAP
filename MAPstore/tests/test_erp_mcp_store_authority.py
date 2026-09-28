"""ERP MCP must preserve the live human store/manager authority boundary."""
import json
import time
from types import SimpleNamespace

import httpx
import jwt
import pytest
from fastapi import Depends, FastAPI
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from MAPstore.backend.domain.erp_models import ErpSupplierOffer
from MAPstore.core.config import settings
from MAPstore.identity import models
from MAPstore.identity.app import create_app
from MAPstore.identity.tokens import issue_access
from MAPstore.runtime.auth import get_auth
from MAPstore.services.shop_erp import mcp_server


HUMANS = {
    "manager-owner": ("platform", "owner", True),
    "manager-admin": ("platform", "admin", True),
    "self-operator": ("platform", "admin", False),
    "merchant-operator": ("merchant", "owner", False),
    "store-member": ("merchant", "member", False),
}


@pytest.fixture
async def erp_mcp_http(monkeypatch):
    monkeypatch.setenv("ENV", "test")
    monkeypatch.setenv("COMMERCE_JWT_KEYS", json.dumps({
        "erp-mcp-test": "commerce-erp-mcp-test-signing-key-at-least-32-bytes"}))
    monkeypatch.setenv("COMMERCE_JWT_ACTIVE_KID", "erp-mcp-test")
    monkeypatch.setenv("JWT_SECRET", "different-thor-test-signing-key-at-least-32-bytes")
    monkeypatch.setattr(settings, "COMMERCE_IDENTITY_URL", "http://identity.test")
    identity_engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    erp_engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with identity_engine.begin() as conn:
            await conn.run_sync(models.Base.metadata.create_all)
        identity_factory = async_sessionmaker(identity_engine, expire_on_commit=False)
        async with identity_factory() as db:
            db.add_all([
                models.Tenant(id="platform", name="Self store", slug="platform",
                              commerce_kind="self_operated"),
                models.Tenant(id="merchant", name="Merchant", slug="merchant"),
                *(models.User(id=user, email=f"{user}@example.test",
                              is_commerce_admin=manager)
                  for user, (_tenant, _role, manager) in HUMANS.items()),
            ])
            await db.flush()
            db.add_all(models.TenantMember(tenant_id=tenant, user_id=user, role=role)
                       for user, (tenant, role, _manager) in HUMANS.items())
            await db.commit()
        async with erp_engine.begin() as conn:
            await conn.run_sync(ErpSupplierOffer.__table__.create)
        erp_factory = async_sessionmaker(erp_engine, expire_on_commit=False)
        async with erp_factory() as db:
            db.add_all(ErpSupplierOffer(
                id=f"{tenant}-offer", tenant_id=tenant, source_channel="fixture",
                external_product_id=f"{tenant}-product", title="Private supplier quote",
                unit_cost_cents=12345, status="active")
                for tenant in ("platform", "merchant"))
            await db.commit()
        queries = []
        event.listen(erp_engine.sync_engine, "before_cursor_execute",
                     lambda _conn, _cursor, sql, _params, _context, _many: queries.append(sql))
        app = FastAPI()
        app.include_router(mcp_server.router)

        async def erp_db():
            async with erp_factory() as db:
                yield db

        app.dependency_overrides[mcp_server.get_db_erp] = erp_db

        @app.get("/v1/erp/store-access-probe")
        async def rest_store_access(_auth=Depends(get_auth)):
            return {"ok": True}

        tokens = {user: issue_access(user, tenant, role, commerce_admin=manager)
                  for user, (tenant, role, manager) in HUMANS.items()}
        async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(identity_factory)),
                base_url="http://identity.test") as identity_http:
            app.state.commerce_identity_http_client = identity_http
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://erp.test") as client:
                yield SimpleNamespace(client=client, identity=identity_http,
                                      tokens=tokens, queries=queries)
    finally:
        await identity_engine.dispose()
        await erp_engine.dispose()


async def rpc(fixture, token, method="tools/call"):
    body = {"jsonrpc": "2.0", "id": 1, "method": method}
    if method == "tools/call":
        body["params"] = {"name": "supplier.list_offers", "arguments": {}}
    return await fixture.client.post("/mcp", json=body,
                                     headers={"authorization": f"Bearer {token}"})


@pytest.mark.parametrize("user", ["manager-owner", "manager-admin"])
@pytest.mark.parametrize("method", ["tools/list", "tools/call"])
async def test_live_manager_is_rejected_by_erp_mcp_like_rest(erp_mcp_http, user, method):
    token = erp_mcp_http.tokens[user]
    headers = {"authorization": f"Bearer {token}"}
    identity = await erp_mcp_http.identity.get("/v1/auth/validate", headers=headers)
    assert identity.status_code == 200, identity.text
    assert identity.json()["account_type"] == "platform_manager"
    assert identity.json()["store_access"] is False
    rest = await erp_mcp_http.client.get("/v1/erp/store-access-probe", headers=headers)
    assert rest.status_code == 403

    response = await rpc(erp_mcp_http, token, method)

    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == -32001
    assert "Commerce managers cannot operate store ERP" in response.json()["error"]["message"]
    assert not any("FROM erp_supplier_offers" in sql for sql in erp_mcp_http.queries)


@pytest.mark.parametrize("user,tenant", [
    ("self-operator", "platform"), ("merchant-operator", "merchant")])
@pytest.mark.parametrize("method", ["tools/list", "tools/call"])
async def test_dedicated_human_store_operator_retains_erp_mcp_access(
        erp_mcp_http, user, tenant, method):
    response = await rpc(erp_mcp_http, erp_mcp_http.tokens[user], method)
    assert response.status_code == 200, response.text
    if method == "tools/call":
        offers = json.loads(response.json()["result"]["content"][0]["text"])["offers"]
        assert [offer["id"] for offer in offers] == [f"{tenant}-offer"]
        assert offers[0]["unit_cost_cents"] == 12345
    else:
        assert "supplier.list_offers" in {
            tool["name"] for tool in response.json()["result"]["tools"]}


async def test_human_store_access_does_not_replace_the_existing_role_gate(erp_mcp_http):
    response = await rpc(erp_mcp_http, erp_mcp_http.tokens["store-member"])
    assert response.status_code == 403
    assert "owner or admin role required" in response.json()["error"]["message"]


@pytest.fixture
def agent_authority(monkeypatch, erp_mcp_http):
    """Stub only the external authority's transport, not Commerce auth helpers."""
    credential = "commerce-thor-erp-mcp-connector-credential-32-bytes"
    assertion_key = "registered-thor-agent-assertion-signing-key-32-bytes"
    monkeypatch.setenv("COMMERCE_THOR_CONNECTOR_TOKEN", credential)
    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", "commerce-erp-mcp-internal-credential-32-bytes")
    monkeypatch.setenv("INTERNAL_TOKEN", "distinct-thor-internal-credential-at-least-32-bytes")
    monkeypatch.setattr(settings, "THOR_PLATFORM_SERVICE_URL", "http://thor.test")
    account = {"id": "registered-agent", "tenant_id": "platform",
               "role": "operator", "scopes": ["erp:read"]}
    state = SimpleNamespace(account=account, revoked=False, calls=[])

    def authority(request):
        state.calls.append(request.url.path)
        assert request.url.host == "thor.test"
        assert request.headers["x-internal-token"] == credential
        assert request.headers["x-service-identity"] == "commerce-agent-connector"
        if request.url.path == "/internal/agent/assertions/verify":
            token = json.loads(request.content)["token"]
            try:
                claims = jwt.decode(token, assertion_key, algorithms=["HS256"])
            except jwt.InvalidTokenError:
                return httpx.Response(401, json={"detail": "invalid registered assertion"})
            return httpx.Response(200, json=claims)
        assert request.url.path == "/internal/agent/resolve"
        assert request.headers["x-agent-account-id"] == account["id"]
        if state.revoked:
            return httpx.Response(403, json={"detail": "agent account revoked"})
        return httpx.Response(200, json=account)

    original_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original_client(
        transport=httpx.MockTransport(authority), **kwargs))

    def assertion():
        return jwt.encode({"sub": account["id"], "tid": account["tenant_id"],
                           "role": account["role"], "scopes": list(account["scopes"]),
                           "typ": "mcp_agent", "jti": "assertion-1",
                           "exp": int(time.time()) + 300}, assertion_key, algorithm="HS256")

    state.assertion = assertion
    return state


async def test_registered_agent_assertion_retains_erp_mcp_access(erp_mcp_http, agent_authority):
    response = await rpc(erp_mcp_http, agent_authority.assertion())
    assert response.status_code == 200, response.text
    offers = json.loads(response.json()["result"]["content"][0]["text"])["offers"]
    assert [offer["id"] for offer in offers] == ["platform-offer"]
    assert agent_authority.calls == [
        "/internal/agent/assertions/verify", "/internal/agent/resolve"]


async def test_registered_agent_still_requires_erp_read_scope(erp_mcp_http, agent_authority):
    agent_authority.account["scopes"] = ["catalog:read"]
    response = await rpc(erp_mcp_http, agent_authority.assertion())
    assert response.status_code == 403
    assert "agent token lacks required scope: erp:read" in response.json()["error"]["message"]


async def test_stale_agent_assertion_still_fails_closed(erp_mcp_http, agent_authority):
    token = agent_authority.assertion()
    agent_authority.account["scopes"] = ["catalog:read"]
    response = await rpc(erp_mcp_http, token)
    assert response.status_code == 401
    assert "agent account assertion is stale" in response.json()["error"]["message"]


async def test_revoked_registered_agent_still_fails_closed(erp_mcp_http, agent_authority):
    agent_authority.revoked = True
    response = await rpc(erp_mcp_http, agent_authority.assertion())
    assert response.status_code == 403
    assert "agent account revoked" in response.json()["error"]["message"]
