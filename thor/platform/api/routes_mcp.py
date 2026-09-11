"""业务 MCP Server 配置 API：agent 通过 MCP 处理业务的连接管理。"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select

from thor.api.deps import get_auth, get_db, require_admin
from thor.domain.models import McpServerDef
from thor.llm_runtime.mcp_client import McpClient, McpError

router = APIRouter(prefix="/v1/mcp-servers", tags=["mcp"])


class McpServerReq(BaseModel):
    name: str
    url: str
    headers: dict = {}
    timeout_seconds: int = 30
    enabled: bool = True


async def _get_owned(db, server_id: str, tenant_id: str) -> McpServerDef:
    server = await db.get(McpServerDef, server_id)
    if not server or server.tenant_id != tenant_id:
        raise HTTPException(404)
    return server


@router.post("", status_code=201)
async def create_mcp_server(req: McpServerReq, auth=Depends(require_admin),
                            db=Depends(get_db)):
    dup = await db.scalar(select(McpServerDef).where(
        McpServerDef.tenant_id == auth.tenant_id,
        McpServerDef.name == req.name))
    if dup:
        raise HTTPException(409, "同名 MCP server 已存在")
    server = McpServerDef(tenant_id=auth.tenant_id, **req.model_dump())
    db.add(server)
    await db.commit()
    return {"id": server.id}


@router.get("")
async def list_mcp_servers(auth=Depends(get_auth), db=Depends(get_db)):
    rows = (await db.execute(select(McpServerDef).where(
        McpServerDef.tenant_id == auth.tenant_id).order_by(
        McpServerDef.created_at.desc()))).scalars().all()
    return [{
        "id": s.id, "name": s.name, "url": s.url,
        "timeout_seconds": s.timeout_seconds, "enabled": s.enabled,
    } for s in rows]


@router.put("/{server_id}")
async def update_mcp_server(server_id: str, req: McpServerReq,
                            auth=Depends(require_admin), db=Depends(get_db)):
    server = await _get_owned(db, server_id, auth.tenant_id)
    dup = await db.scalar(select(McpServerDef).where(
        McpServerDef.tenant_id == auth.tenant_id,
        McpServerDef.name == req.name,
        McpServerDef.id != server_id))
    if dup:
        raise HTTPException(409, "同名 MCP server 已存在")
    for key, value in req.model_dump().items():
        setattr(server, key, value)
    await db.commit()
    return {"ok": True}


@router.delete("/{server_id}")
async def delete_mcp_server(server_id: str, auth=Depends(require_admin),
                            db=Depends(get_db)):
    server = await _get_owned(db, server_id, auth.tenant_id)
    await db.delete(server)
    await db.commit()
    return {"ok": True}


@router.post("/{server_id}/test")
async def test_mcp_server(server_id: str, auth=Depends(require_admin),
                          db=Depends(get_db)):
    """连接 MCP server 并列出工具（连通性 + 工具预览）。"""
    server = await _get_owned(db, server_id, auth.tenant_id)
    try:
        client = McpClient(server.url, headers=server.headers,
                           timeout=server.timeout_seconds)
        await client.initialize()
        tools = await client.list_tools()
    except McpError as exc:
        raise HTTPException(422, f"MCP 连接失败: {exc}")
    return {"ok": True, "tools": [
        {"name": t.get("name", ""), "description": t.get("description", "")}
        for t in tools]}
