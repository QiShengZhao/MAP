"""ERP MCP Server 协议层测试（JSON-RPC 2.0 over Streamable HTTP）。

覆盖：initialize / initialized 通知 / tools/list / tools/call 分发 /
认证失败 / 未知工具 / 业务错误（采购单不存在）。

MCP 是 Agent 平台进入电商域的唯一内部、认证边界；默认 ERP 不再把旧
Agent/铺货审批动作发布为 MCP 工具。本文件因此只固定电商自主可读工具契约。
工具内层查询逻辑（真实 DB/RLS）由 shop-erp 集成环境覆盖。
"""
import pytest
from httpx import ASGITransport, AsyncClient

from MAPstore.runtime.auth import AuthContext
from MAPstore.services.shop_erp import mcp_server as mcp_mod
from MAPstore.services.shop_erp.mcp_server import router


class _ScalarsResult:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class FakeDb:
    """最小 DB 桩：scalars 返回空、scalar 返回 None（查询类工具的空库行为）。"""

    # set_tenant_context is a no-op for a non-PostgreSQL test session.
    bind = None

    async def scalars(self, stmt):
        return _ScalarsResult([])

    async def scalar(self, stmt):
        return None


@pytest.fixture
def client(monkeypatch):
    app = __import__("fastapi").FastAPI()
    app.include_router(router)
    fake_db = FakeDb()
    # mcp_server 绑定 CATALOG 逻辑库（get_db_erp），须覆盖该依赖而非默认 get_db
    app.dependency_overrides[mcp_mod.get_db_erp] = lambda: fake_db
    # MCP protocol tests isolate JSON-RPC framing from Catalog transport.  The
    # production handler is intentionally RPC-only after service separation;
    # return an empty authoritative snapshot here instead of reopening a
    # cross-database ORM fallback through FakeDb.
    async def empty_product_search(_self, _tenant_id, *, query="", db=None):
        return {}
    monkeypatch.setattr(
        mcp_mod.CatalogClient, "products_search", empty_product_search)
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


@pytest.fixture
def auth_ctx():
    return AuthContext(user_id="u1", tenant_id="t1", role="owner",
                       account_type="merchant", store_access=True)


async def _rpc(client, method, params=None, rid=1, token="tok"):
    headers = {"Authorization": f"Bearer {token}"}
    body = {"jsonrpc": "2.0", "id": rid, "method": method}
    if params is not None:
        body["params"] = params
    return await client.post("/mcp", json=body, headers=headers)


async def test_initialize(client):
    r = await _rpc(client, "initialize",
                   {"protocolVersion": "2025-03-26",
                    "capabilities": {}, "clientInfo": {}}, rid=0)
    assert r.status_code == 200
    result = r.json()["result"]
    assert result["protocolVersion"] == "2025-03-26"
    assert result["serverInfo"]["name"] == "map-erp-mcp"


async def test_initialized_notification(client):
    r = await _rpc(client, "notifications/initialized", rid=None)
    assert r.status_code == 202


async def test_tools_list_requires_auth(client):
    r = await _rpc(client, "tools/list", token="")
    assert r.status_code == 401
    assert "error" in r.json()


async def test_tools_list(client, monkeypatch, auth_ctx):
    async def fake_auth(request, cred, db):
        return auth_ctx
    monkeypatch.setattr(mcp_mod, "get_auth", fake_auth)
    r = await _rpc(client, "tools/list")
    assert r.status_code == 200
    tools = r.json()["result"]["tools"]
    names = [t["name"] for t in tools]
    assert names == ["product.search", "inventory.get_available",
                     "replenishment.suggest", "supplier.list_offers",
                     "purchase.list", "purchase.track"]
    # 供货导入只能走 ERP 自己的「拉取 → 冻结预览 → 显式 apply」流程；
    # 旧 Agent/distribution 写动作不能通过 MCP 重新暴露为旁路。
    assert {"channel.sync_1688", "distribution.plan", "distribution.approve"}.isdisjoint(names)
    for t in tools:
        assert t["inputSchema"]["type"] == "object"


async def test_call_product_search_empty(client, monkeypatch, auth_ctx):
    async def fake_auth(request, cred, db):
        return auth_ctx
    monkeypatch.setattr(mcp_mod, "get_auth", fake_auth)
    r = await _rpc(client, "tools/call",
                   {"name": "product.search", "arguments": {"keyword": "x"}})
    assert r.status_code == 200
    result = r.json()["result"]
    assert result["isError"] is False
    assert result["content"][0]["type"] == "text"


async def test_call_unknown_tool(client, monkeypatch, auth_ctx):
    async def fake_auth(request, cred, db):
        return auth_ctx
    monkeypatch.setattr(mcp_mod, "get_auth", fake_auth)
    r = await _rpc(client, "tools/call",
                   {"name": "no.such.tool", "arguments": {}})
    assert r.status_code == 200
    assert r.json()["error"]["code"] == -32602


async def test_call_purchase_track_not_found(client, monkeypatch, auth_ctx):
    async def fake_auth(request, cred, db):
        return auth_ctx
    monkeypatch.setattr(mcp_mod, "get_auth", fake_auth)
    r = await _rpc(client, "tools/call",
                   {"name": "purchase.track", "arguments": {"po_id": "x"}})
    assert r.status_code == 200
    assert r.json()["error"]["code"] == -32002


async def test_method_not_found(client, monkeypatch, auth_ctx):
    async def fake_auth(request, cred, db):
        return auth_ctx
    monkeypatch.setattr(mcp_mod, "get_auth", fake_auth)
    r = await _rpc(client, "ping")
    assert r.status_code == 200
    assert r.json()["error"]["code"] == -32601


async def test_invalid_request(client):
    r = await client.post("/mcp", json={"foo": 1})
    assert r.status_code == 400
    assert r.json()["error"]["code"] == -32600


async def test_parse_error(client):
    r = await client.post("/mcp", content=b"{not-json",
                          headers={"Content-Type": "application/json"})
    assert r.status_code == 400
    assert r.json()["error"]["code"] == -32700
