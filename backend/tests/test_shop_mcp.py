"""商城运营 MCP 的协议、安全元数据与参数边界测试。"""
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from MAPstore.runtime.auth import AuthContext
from MAPstore.services.shop_order import mcp_server as mcp_mod
from MAPstore.services.shop_order.mcp_server import RpcError, router


class FakeDb:
    bind = None


@pytest.fixture
def client(monkeypatch):
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[mcp_mod.get_db_order] = lambda: FakeDb()

    async def no_service_context(_db):
        return None
    monkeypatch.setattr(mcp_mod, "set_service_context", no_service_context)
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


@pytest.fixture
def owner():
    return AuthContext(user_id="u1", tenant_id="shop-tenant", role="owner")


async def _rpc(client, method, params=None, rid=1, token="tok"):
    headers = {"Authorization": f"Bearer {token}"}
    body = {"jsonrpc": "2.0", "id": rid, "method": method}
    if params is not None:
        body["params"] = params
    return await client.post("/mcp", json=body, headers=headers)


async def test_initialize(client):
    response = await _rpc(client, "initialize", {
        "protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {},
    }, rid=0)
    assert response.status_code == 200
    assert response.json()["result"]["serverInfo"]["name"] == "map-shop-mcp"


async def test_tools_are_owner_only_and_strictly_read_only(
        client, monkeypatch, owner):
    async def fake_auth(*_args):
        return owner
    monkeypatch.setattr(mcp_mod, "get_auth", fake_auth)
    response = await _rpc(client, "tools/list")
    assert response.status_code == 200
    tools = {item["name"]: item for item in response.json()["result"]["tools"]}
    assert tools["operations.overview"]["annotations"]["readOnlyHint"] is True
    assert set(tools) == {
        "operations.overview", "orders.search", "orders.get",
        "fulfillment.list_exceptions", "refunds.list_pending",
    }
    assert all(item["annotations"]["readOnlyHint"] is True
               for item in tools.values())
    # A client-provided approval hint is not a verifiable money-safety gate.
    # The MCP adapter therefore never publishes mutable order tools.
    assert "fulfillment.create_shipment" not in tools
    assert "refunds.execute" not in tools


async def test_member_cannot_list_tools(client, monkeypatch):
    async def fake_auth(*_args):
        return AuthContext(user_id="u2", tenant_id="shop-tenant", role="member")
    monkeypatch.setattr(mcp_mod, "get_auth", fake_auth)
    response = await _rpc(client, "tools/list")
    assert response.status_code == 403
    assert "owner or admin" in response.json()["error"]["message"]


async def test_order_lookup_requires_identifier(client, monkeypatch, owner):
    async def fake_auth(*_args):
        return owner
    monkeypatch.setattr(mcp_mod, "get_auth", fake_auth)
    response = await _rpc(client, "tools/call", {
        "name": "orders.get", "arguments": {},
    })
    assert response.status_code == 200
    assert response.json()["error"]["code"] == -32602


async def test_unknown_tool_is_rejected(client, monkeypatch, owner):
    async def fake_auth(*_args):
        return owner
    monkeypatch.setattr(mcp_mod, "get_auth", fake_auth)
    response = await _rpc(client, "tools/call", {
        "name": "not.real", "arguments": {},
    })
    assert response.status_code == 200
    assert response.json()["error"]["code"] == -32602


@pytest.mark.parametrize("name", ["fulfillment.create_shipment", "refunds.execute"])
async def test_mutating_order_tools_are_rejected_without_a_server_side_receipt(
        client, monkeypatch, owner, name):
    async def fake_auth(*_args):
        return owner
    monkeypatch.setattr(mcp_mod, "get_auth", fake_auth)
    response = await _rpc(client, "tools/call", {
        "name": name, "arguments": {"order_id": "o-1"},
    })
    assert response.status_code == 200
    assert response.json()["error"]["code"] == -32602
