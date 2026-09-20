"""MCP 工具元数据在模型 schema 与执行审批之间的隔离测试。"""
from types import SimpleNamespace

from thor.llm_runtime import mcp_client
from thor.security.jwt_keys import verify


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return self

    def all(self):
        return self._rows


class _Db:
    async def execute(self, _statement):
        return _Result([SimpleNamespace(
            name="shop-mcp", url="http://shop-order:8000/mcp",
            headers={}, timeout_seconds=30,
        )])


async def test_load_tools_keeps_approval_metadata_out_of_model_schema(monkeypatch):
    class FakeClient:
        def __init__(self, *_args, **_kwargs):
            pass

        async def initialize(self):
            return {}

        async def list_tools(self):
            return [
                {"name": "orders.search", "description": "read",
                 "inputSchema": {"type": "object", "properties": {}}},
                {"name": "refunds.execute", "description": "write",
                 "inputSchema": {"type": "object", "properties": {}},
                 "_meta": {"map": {"risk": "critical",
                                     "requires_approval": True}}},
            ]

    monkeypatch.setattr(mcp_client, "McpClient", FakeClient)
    tools = await mcp_client.load_tools(_Db(), "tenant-1")
    write = "mcp.shop-mcp.refunds.execute"
    assert mcp_client.requires_approval(tools, write) is True
    assert mcp_client.requires_approval(tools, "mcp.shop-mcp.orders.search") is False
    schemas = mcp_client.schemas(tools)
    assert [item["function"]["name"] for item in schemas] == [
        "mcp.shop-mcp.orders.search", write]
    assert all("requires_approval" not in item for item in schemas)


async def test_runtime_headers_issue_an_ephemeral_agent_assertion():
    class Db:
        async def scalar(self, _statement):
            return SimpleNamespace(
                id="agent-1", tenant_id="tenant-1", role="operator",
                scopes=["commerce:read"],
            )

    server = SimpleNamespace(headers={
        "X-MAP-MCP-Agent-ID": "agent-1", "X-Trace": "trace",
    })
    headers = await mcp_client._runtime_headers(Db(), "tenant-1", server)
    assert headers["X-Trace"] == "trace"
    assert "X-MAP-MCP-Agent-ID" not in headers
    claims = verify(headers["Authorization"].removeprefix("Bearer "))
    assert claims["typ"] == "mcp_agent"
    assert claims["sub"] == "agent-1"
    assert claims["tid"] == "tenant-1"
    assert claims["scopes"] == ["commerce:read"]


async def test_shop_mcp_auth_rechecks_signed_agent_account(monkeypatch):
    from starlette.requests import Request
    from MAPstore.runtime import auth as shop_auth
    from thor.platform.infra import service_client
    from thor.security.jwt_keys import issue_mcp_agent

    class Redis:
        async def exists(self, _key):
            return False

    async def fake_redis():
        return Redis()

    async def resolve(account_id):
        assert account_id == "agent-1"
        return {
            "id": "agent-1", "tenant_id": "tenant-1", "role": "operator",
            "scopes": ["commerce:read"],
        }

    monkeypatch.setattr(shop_auth, "get_redis", fake_redis)
    monkeypatch.setattr(service_client.platform_client,
                        "resolve_agent_account", resolve)
    assertion = issue_mcp_agent(
        "agent-1", "tenant-1", "operator", ["commerce:read"])
    request = Request({
        "type": "http", "method": "POST", "path": "/mcp",
        "headers": [(b"authorization", f"Bearer {assertion}".encode())],
        "query_string": b"", "server": ("test", 80), "scheme": "http",
    })
    context = await shop_auth.get_mcp_auth(request)
    assert context.actor_kind == "agent"
    assert context.tenant_id == "tenant-1"
    assert context.scopes == ("commerce:read",)
