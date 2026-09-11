"""轻量 MCP Streamable HTTP 客户端（零新依赖，基于 httpx）。

用于让平台 agent 通过 MCP 调用业务系统工具（如 ERP MCP server）。
协议：JSON-RPC 2.0 over HTTP，支持 application/json 与 SSE 两种响应。
安全：超时、响应大小限制、URL scheme 校验（管理员显式配置可信业务地址）。

工具命名空间：mcp.<server_name>.<tool_name>，避免与内置工具冲突。
"""
import json
import logging

import httpx
from sqlalchemy import select

log = logging.getLogger("runtime.mcp")

PROTOCOL_VERSION = "2025-03-26"
MAX_RESPONSE_BYTES = 1024 * 1024
_HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
}
# This configuration marker identifies a revocable AgentServiceAccount.  It is
# deliberately *not* forwarded as an HTTP header: the runtime turns it into a
# fresh, short-lived signed assertion for each MCP connection.
_AGENT_ACCOUNT_HEADER = "X-MAP-MCP-Agent-ID"


class McpError(RuntimeError):
    pass


async def _runtime_headers(db, tenant_id: str, server) -> dict:
    """Build outgoing MCP headers without persisting a reusable agent secret.

    Ordinary configured headers retain their generic MCP behavior.  A server
    with ``X-MAP-MCP-Agent-ID`` instead receives a signed assertion generated
    from the still-active, tenant-owned service account at invocation time.
    """
    headers = dict(server.headers or {})
    account_id = str(headers.pop(_AGENT_ACCOUNT_HEADER, "") or "").strip()
    if not account_id:
        return headers
    from agent.domain.d5_roles import AgentServiceAccount
    from agent.security.jwt_keys import issue_mcp_agent
    account = await db.scalar(select(AgentServiceAccount).where(
        AgentServiceAccount.id == account_id,
        AgentServiceAccount.tenant_id == tenant_id,
        AgentServiceAccount.active.is_(True)))
    if account is None:
        raise McpError("configured MCP service account is unavailable")
    headers["Authorization"] = "Bearer " + issue_mcp_agent(
        account.id, account.tenant_id, account.role,
        [str(scope) for scope in (account.scopes or [])])
    return headers


class McpClient:
    def __init__(self, url: str, headers: dict | None = None,
                 timeout: int = 30):
        if not url.startswith(("http://", "https://")):
            raise McpError(f"invalid MCP url: {url}")
        self.url = url
        self.headers = dict(headers or {})
        self.timeout = timeout
        self.session_id = ""

    async def _post(self, payload: dict) -> dict:
        headers = {**_HEADERS, **self.headers}
        if self.session_id:
            headers["mcp-session-id"] = self.session_id
        try:
            async with httpx.AsyncClient(
                    timeout=httpx.Timeout(self.timeout)) as client:
                resp = await client.post(self.url, json=payload,
                                         headers=headers)
        except httpx.HTTPError as exc:
            raise McpError(f"MCP request failed: {exc}") from exc
        if resp.status_code >= 400:
            raise McpError(f"MCP HTTP {resp.status_code}")
        if len(resp.content) > MAX_RESPONSE_BYTES:
            raise McpError("MCP response too large (>{})".format(
                MAX_RESPONSE_BYTES))
        sid = resp.headers.get("mcp-session-id")
        if sid:
            self.session_id = sid
        content_type = resp.headers.get("content-type", "").lower()
        if "text/event-stream" in content_type:
            return _parse_sse_message(resp.content)
        try:
            return resp.json()
        except json.JSONDecodeError as exc:
            raise McpError("MCP response is not JSON") from exc

    async def initialize(self) -> dict:
        resp = await self._post({
            "jsonrpc": "2.0", "id": 0, "method": "initialize",
            "params": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "map-agent", "version": "1.0.0"},
            },
        })
        _raise_if_error(resp)
        try:  # initialized 通知（无 id，忽略失败）
            await self._post({"jsonrpc": "2.0",
                              "method": "notifications/initialized",
                              "params": {}})
        except Exception:  # noqa: BLE001
            pass
        return resp.get("result") or {}

    async def list_tools(self) -> list[dict]:
        resp = await self._post({"jsonrpc": "2.0", "id": 1,
                                 "method": "tools/list", "params": {}})
        _raise_if_error(resp)
        return (resp.get("result") or {}).get("tools") or []

    async def call_tool(self, name: str, args: dict) -> str:
        resp = await self._post({
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": name, "arguments": args or {}},
        })
        _raise_if_error(resp)
        result = resp.get("result") or {}
        content = result.get("content") or []
        text = "".join(c.get("text", "") for c in content
                       if isinstance(c, dict) and c.get("type") == "text")
        if result.get("isError"):
            raise McpError(f"MCP tool {name} error: {text[:500]}")
        return text or json.dumps(result, ensure_ascii=False)


def _raise_if_error(msg: dict) -> None:
    if "error" in msg:
        err = msg["error"]
        raise McpError(f"MCP error {err.get('code')}: {err.get('message')}")


def _parse_sse_message(body: bytes) -> dict:
    """解析 SSE 响应，取第一条 message 事件的 data（JSON）。"""
    text = body.decode("utf-8", errors="replace")
    data_lines = []
    for line in text.splitlines():
        if line.startswith("data:"):
            data_lines.append(line[5:].strip())
        elif line.startswith("event:") and data_lines:
            break
    data = "".join(data_lines)
    if not data or data == "[DONE]":
        raise McpError("MCP SSE response has no message data")
    try:
        return json.loads(data)
    except json.JSONDecodeError as exc:
        raise McpError("MCP SSE data is not JSON") from exc


async def load_tools(db, tenant_id: str) -> dict:
    """加载租户全部启用 MCP server 的工具及其不可降级的风险元数据。

    返回值是 ``{mcp.<server>.<tool>: {schema, requires_approval, risk}}``。
    ``schema`` 才会发送给模型；审批元数据仅留在执行器侧，不能由提示词或
    工作流 JSON 覆盖。

    单个 server 故障不影响其他 server（记录日志后跳过）。
    """
    from agent.domain.models import McpServerDef
    servers = (await db.execute(select(McpServerDef).where(
        McpServerDef.tenant_id == tenant_id,
        McpServerDef.enabled == True))).scalars().all()  # noqa: E712
    out = {}
    for server in servers:
        try:
            client = McpClient(server.url,
                               headers=await _runtime_headers(
                                   db, tenant_id, server),
                               timeout=server.timeout_seconds)
            await client.initialize()
            for tool in await client.list_tools():
                name = tool.get("name", "")
                if not name:
                    continue
                full = f"mcp.{server.name}.{name}"
                map_meta = (tool.get("_meta") or {}).get("map") or {}
                out[full] = {
                    "schema": {
                        "type": "function",
                        "function": {
                            "name": full,
                            "description": tool.get("description", ""),
                            "parameters": tool.get("inputSchema") or {
                                "type": "object", "properties": {}},
                        },
                    },
                    "requires_approval": bool(
                        map_meta.get("requires_approval", False)),
                    "risk": str(map_meta.get("risk") or "low"),
                }
        except Exception:  # noqa: BLE001
            log.exception("load MCP tools failed: %s (%s)",
                          server.name, server.url)
    return out


def schemas(tools: dict | None) -> list[dict]:
    """Extract OpenAI-compatible schemas without leaking private metadata."""
    return [item["schema"] for item in (tools or {}).values()
            if isinstance(item, dict) and isinstance(item.get("schema"), dict)]


def requires_approval(tools: dict | None, full_name: str) -> bool:
    """Whether the MCP authority marked a tool as requiring human approval."""
    item = (tools or {}).get(full_name) or {}
    return bool(isinstance(item, dict) and item.get("requires_approval"))


async def call_tool(db, tenant_id: str, full_name: str, args: dict) -> str:
    """按 mcp.<server>.<tool> 全名调用；server 不存在或禁用则报错。"""
    parts = full_name.split(".")
    if len(parts) < 3 or parts[0] != "mcp":
        raise McpError(f"not an mcp tool: {full_name}")
    server_name, tool_name = parts[1], ".".join(parts[2:])
    from agent.domain.models import McpServerDef
    server = await db.scalar(select(McpServerDef).where(
        McpServerDef.tenant_id == tenant_id,
        McpServerDef.name == server_name,
        McpServerDef.enabled == True))  # noqa: E712
    if not server:
        raise McpError(f"MCP server not found: {server_name}")
    client = McpClient(server.url,
                       headers=await _runtime_headers(db, tenant_id, server),
                       timeout=server.timeout_seconds)
    await client.initialize()
    return await client.call_tool(tool_name, args)
