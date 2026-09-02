"""shop-erp MCP Streamable HTTP Server（JSON-RPC 2.0 over HTTP，零额外依赖）。

平台编排引擎通过 mcp.<server>.<tool> 命名空间调用这里的工具，让 agent
在编排中直接处理 ERP 业务数据（查库存 / 补货建议 / 采购跟踪 / 供应商报价）。

设计原则：
- 只暴露低风险查询 / 分析工具；写入类操作（发布 / 库存调整 / 创建采购单）
  仍走 ERP 自身审批流（agent_tools.requires_approval），不在 MCP 暴露。
- 认证复用平台 JWT（Authorization: Bearer <token>），与 /v1/erp/* 同一套
  RLS 租户隔离，管理员在「MCP 配置」页填写该 header 即可接入。
- 无状态会话：忽略 mcp-session-id，每次请求独立校验。

启动后挂载于：POST http://<host>:8040/mcp
"""
import json
import logging

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import select

from MAPstore.runtime.auth import AuthContext, get_mcp_auth as get_auth
from MAPstore.backend.domain.erp_models import (
    ErpPurchaseOrder, ErpSupplier, ErpSupplierOffer,
)
from app.infra.db import get_db_for, set_tenant_context
from app.infra.db_bindings import ERP
from app.infra.service_client import CatalogClient
from MAPstore.services.shop_erp.stock_ops import query_available_inventory

log = logging.getLogger("shop_erp.mcp")
router = APIRouter(prefix="/mcp", tags=["mcp"])
get_db_erp = get_db_for(ERP)

PROTOCOL_VERSION = "2025-03-26"
SERVER_INFO = {"name": "map-erp-mcp", "version": "1.0.0"}

# 工具目录（JSON Schema 输入）：全部只读，与业务审批流解耦
TOOLS = [
    {
        "name": "product.search",
        "description": "按关键字搜索 ERP 商品（名称模糊匹配），返回商品与库存概况；"
                       "可指定供货源渠道（如 1688）过滤",
        "inputSchema": {"type": "object", "properties": {
            "keyword": {"type": "string", "description": "商品名称关键字"},
            "source_channel": {"type": "string",
                                "description": "供货源渠道过滤（1688/self 等）"},
            "limit": {"type": "integer", "description": "最多返回条数，默认 20"},
        }},
    },
    {
        "name": "inventory.get_available",
        "description": "查询各仓库存：可用 / 锁定 / 安全库存，可按商品或关键字过滤，"
                       "可只看低库存",
        "inputSchema": {"type": "object", "properties": {
            "product_id": {"type": "string"},
            "keyword": {"type": "string"},
            "low_stock_only": {"type": "boolean",
                               "description": "只看可用库存 <= 安全库存的商品"},
        }},
    },
    {
        "name": "replenishment.suggest",
        "description": "基于再订货点模型生成补货建议：近30日销量、再订货点、"
                       "在途量、建议补货量、紧急度（urgent/soon/ok）",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "supplier.list_offers",
        "description": "查询活跃供应商报价（按到岸成本排序），可按商品过滤",
        "inputSchema": {"type": "object", "properties": {
            "product_id": {"type": "string"},
        }},
    },
    {
        "name": "purchase.list",
        "description": "查询采购单列表，可按状态过滤（draft/issued/confirmed/"
                       "received/partial/cancelled）",
        "inputSchema": {"type": "object", "properties": {
            "status": {"type": "string"},
            "limit": {"type": "integer", "description": "最多返回条数，默认 20"},
        }},
    },
    {
        "name": "purchase.track",
        "description": "跟踪单个采购单生命周期：状态、供应商状态、下发/期望到货/"
                       "确认/收货时间",
        "inputSchema": {"type": "object",
                        "required": ["po_id"],
                        "properties": {"po_id": {"type": "string"}}},
    },
    {
        "name": "channel.sync_1688",
        "description": "同步 1688 供货源：拉取 offer → AI 选品入库（创建待审批导入"
                       "任务，商品 active=false）。安全：只产生 awaiting_approval 任务",
        "inputSchema": {"type": "object", "properties": {
            "limit": {"type": "integer", "description": "拉取 offer 上限，默认 20"},
        }},
    },
    {
        "name": "distribution.plan",
        "description": "AI 铺货分发：选取商品 → AI 生成 listing → 产出待审批铺货"
                       "计划（审批后才上架），返回 run_id",
        "inputSchema": {"type": "object", "properties": {
            "product_ids": {"type": "array", "items": {"type": "string"},
                             "description": "指定商品；为空则按筛选条件选取"},
            "channel": {"type": "string",
                         "description": "目标渠道，默认 self（自有商城）"},
            "langs": {"type": "array", "items": {"type": "string"},
                       "description": "listing 语种，默认 [en]"},
            "only_inactive": {"type": "boolean",
                               "description": "仅未上架商品，默认 true"},
            "from_source_channel": {"type": "string",
                                     "description": "仅取某供货源导入的商品，如 1688"},
        }},
    },
    {
        "name": "distribution.approve",
        "description": "审批通过铺货计划并执行上架（写操作，由编排 approval 节点"
                       "人工门控后调用）",
        "inputSchema": {"type": "object", "required": ["run_id"],
                        "properties": {"run_id": {"type": "string"}}},
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        # The platform MCP client turns this into a workflow HITL gate before
        # the tool can be invoked.  Keeping the declaration at the authority
        # prevents an LLM prompt or workflow author from downgrading the risk.
        "_meta": {"map": {"risk": "high", "requires_approval": True}},
    },
]


class RpcError(Exception):
    def __init__(self, code: int, message: str, http_status: int = 200):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status


def _iso(dt) -> str | None:
    return dt.isoformat() if dt else None


async def _require_auth(request: Request, db) -> AuthContext:
    """从 Authorization Bearer 解析平台 JWT，并设置租户 RLS 上下文。"""
    try:
        auth = await get_auth(request, None, db)
    except Exception as exc:  # noqa: BLE001
        status = int(getattr(exc, "status_code", 500))
        detail = getattr(exc, "detail", str(exc))
        raise RpcError(-32001, f"auth failed: {detail}",
                       http_status=status) from exc
    if not auth.is_admin and not (
            auth.actor_kind == "agent" and auth.role in {
                "operator", "manager", "operations", "warehouse", "finance"}):
        raise RpcError(-32001, "owner or admin role required", http_status=403)
    # The MCP endpoint authenticates independently of the normal FastAPI
    # dependency chain, so establish the PostgreSQL RLS tenant context here
    # before any ERP authority query is issued.
    await set_tenant_context(db, auth.tenant_id)
    return auth


def _require_scope(auth: AuthContext, tool_name: str) -> None:
    """Limit non-human MCP accounts to their explicit ERP capabilities."""
    if auth.is_admin:
        return
    mutating = {"channel.sync_1688", "distribution.plan", "distribution.approve"}
    required = "erp:manage" if tool_name in mutating else "erp:read"
    if required not in set(auth.scopes):
        raise RpcError(-32001, f"agent token lacks required scope: {required}",
                       http_status=403)


# ---------- 工具实现 ----------
async def _handle_tool(auth: AuthContext, db, name: str, args: dict) -> dict:
    _require_scope(auth, name)
    if name == "product.search":
        keyword = str(args.get("keyword") or "").strip()
        source_channel = str(args.get("source_channel") or "").strip()
        limit = min(int(args.get("limit") or 20), 100)
        from MAPstore.backend.domain.erp_models import ErpProductExtra
        rows = await CatalogClient().products_search(
            auth.tenant_id, query=keyword, db=db)
        ids = list(rows)[:limit]
        extras = {e.product_id: e for e in (await db.scalars(select(
            ErpProductExtra).where(
                ErpProductExtra.tenant_id == auth.tenant_id,
                ErpProductExtra.product_id.in_(ids)))).all()}
        return {"items": [{
            "id": p.id, "name": p.name, "price_cents": p.price_cents,
            "currency": p.currency, "stock": p.stock,
            "reserved_stock": p.reserved_stock, "safety_stock": p.safety_stock,
            "category_id": p.category_id, "active": p.active,
            "source_channel": extras.get(p.id).source_channel
            if p.id in extras else "",
        } for p in (rows[k] for k in ids)
          if not source_channel or p.id in extras and
          extras[p.id].source_channel == source_channel]}

    if name == "inventory.get_available":
        # 查询已提炼到 stock_ops.py（委托，不是复制两份）——批次 F 收尾把
        # 这段接进统一注册表的 commerce.inventory.get_available handler
        # 时顺带做的移动，见 stock_ops.query_available_inventory 的
        # docstring。
        return await query_available_inventory(db, auth, args)

    if name == "replenishment.suggest":
        from MAPstore.services.shop_erp.api import purchase_suggestions
        return await purchase_suggestions(auth, db)

    if name == "supplier.list_offers":
        product_id = str(args.get("product_id") or "") or None
        q = select(ErpSupplierOffer).where(
            ErpSupplierOffer.tenant_id == auth.tenant_id,
            ErpSupplierOffer.status == "active")
        if product_id:
            q = q.where(ErpSupplierOffer.product_id == product_id)
        rows = (await db.scalars(q.order_by(
            ErpSupplierOffer.unit_cost_cents,
            ErpSupplierOffer.last_seen_at.desc()).limit(100))).all()
        return {"offers": [{
            "id": o.id, "source_channel": o.source_channel,
            "product_id": o.product_id, "variant_id": o.variant_id,
            "title": o.title, "unit_cost_cents": o.unit_cost_cents,
            "shipping_cost_cents": o.shipping_cost_cents,
            "landed_cost_cents": o.landed_cost_cents,
            "currency": o.currency, "moq": o.moq,
            "lead_time_days": o.lead_time_days,
            "available_qty": o.available_qty, "quality_score": o.quality_score,
        } for o in rows]}

    if name == "purchase.list":
        status = str(args.get("status") or "").strip() or None
        limit = min(int(args.get("limit") or 20), 100)
        q = select(ErpPurchaseOrder).where(
            ErpPurchaseOrder.tenant_id == auth.tenant_id)
        if status:
            q = q.where(ErpPurchaseOrder.status == status)
        rows = (await db.scalars(q.order_by(
            ErpPurchaseOrder.created_at.desc()).limit(limit))).all()
        suppliers = {s.id: s.name for s in (await db.scalars(select(
            ErpSupplier).where(
                ErpSupplier.tenant_id == auth.tenant_id))).all()}
        return {"orders": [{
            "id": o.id, "po_no": o.po_no,
            "supplier_name": suppliers.get(o.supplier_id, ""),
            "status": o.status, "supplier_status": o.supplier_status,
            "total_cents": o.total_cents,
            "issued_at": _iso(o.issued_at),
            "expected_at": _iso(o.expected_at),
            "created_at": _iso(o.created_at),
        } for o in rows]}

    if name == "purchase.track":
        po_id = str(args.get("po_id") or "")
        po = await db.scalar(select(ErpPurchaseOrder).where(
            ErpPurchaseOrder.tenant_id == auth.tenant_id,
            ErpPurchaseOrder.id == po_id))
        if not po:
            raise RpcError(-32002, f"purchase order not found: {po_id}")
        supplier = await db.scalar(select(ErpSupplier).where(
            ErpSupplier.tenant_id == auth.tenant_id,
            ErpSupplier.id == po.supplier_id))
        return {
            "id": po.id, "po_no": po.po_no,
            "supplier_name": supplier.name if supplier else "",
            "status": po.status, "supplier_status": po.supplier_status,
            "total_cents": po.total_cents, "note": po.note,
            "issued_at": _iso(po.issued_at),
            "confirmed_at": _iso(po.confirmed_at),
            "expected_at": _iso(po.expected_at),
            "received_at": _iso(po.received_at),
            "cancelled_at": _iso(po.cancelled_at),
            "created_at": _iso(po.created_at),
        }

    if name == "channel.sync_1688":
        # 拉取 1688 offer → AI 选品入库（awaiting_approval，商品 active=false）
        from MAPstore.services.shop_erp.connectors import get_connector
        c = get_connector("1688")
        res = await c.ingest_offers(
            db=db, auth=auth, limit=min(int(args.get("limit") or 20), 50))
        if not res.success:
            raise RpcError(-32003, res.error or "1688 sync failed")
        return res.data

    if name == "distribution.plan":
        # 复用 ERP 铺货分发：AI listing → awaiting_approval 计划
        from MAPstore.services.shop_erp.api import DistributionRunIn, run_distribution
        pids = args.get("product_ids") or []
        body = DistributionRunIn(
            product_ids=[str(x) for x in pids],
            channel=str(args.get("channel") or "self"),
            langs=list(args.get("langs") or ["en"]),
            only_inactive=bool(args.get("only_inactive", True)),
            from_source_channel=str(args.get("from_source_channel") or ""))
        return await run_distribution(body, auth, db)

    if name == "distribution.approve":
        # 写操作：审批通过 → 上架。调用方（编排 approval 节点）已人工门控。
        from MAPstore.services.shop_erp.api import approve_agent_run
        return await approve_agent_run(str(args.get("run_id") or ""), auth, db)

    raise RpcError(-32602, f"unknown tool: {name}")


# ---------- JSON-RPC 分发 ----------
@router.post("")
async def rpc(request: Request, db=Depends(get_db_erp)):
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"jsonrpc": "2.0", "id": None,
                             "error": {"code": -32700,
                                       "message": "parse error"}},
                            status_code=400)
    if body.get("jsonrpc") != "2.0" or not isinstance(
            body.get("method"), str):
        return JSONResponse({"jsonrpc": "2.0", "id": body.get("id"),
                             "error": {"code": -32600,
                                       "message": "invalid request"}},
                            status_code=400)
    method = body["method"]
    rid = body.get("id")
    try:
        if method == "initialize":
            params = body.get("params") or {}
            return {"jsonrpc": "2.0", "id": rid, "result": {
                "protocolVersion": params.get("protocolVersion",
                                              PROTOCOL_VERSION),
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
            }}
        if method == "notifications/initialized":
            return Response(status_code=202)
        if method == "tools/list":
            await _require_auth(request, db)
            return {"jsonrpc": "2.0", "id": rid,
                    "result": {"tools": TOOLS}}
        if method == "tools/call":
            auth = await _require_auth(request, db)
            params = body.get("params") or {}
            name = str(params.get("name") or "")
            args = params.get("arguments") or {}
            if not isinstance(args, dict):
                args = {}
            result = await _handle_tool(auth, db, name, args)
            return {"jsonrpc": "2.0", "id": rid, "result": {
                "content": [{"type": "text",
                             "text": json.dumps(result,
                                                ensure_ascii=False)}],
                "isError": False,
            }}
        raise RpcError(-32601, f"method not found: {method}")
    except RpcError as exc:
        return JSONResponse({"jsonrpc": "2.0", "id": rid,
                             "error": {"code": exc.code,
                                       "message": exc.message}},
                            status_code=exc.http_status)
    except Exception as exc:  # noqa: BLE001
        log.exception("MCP %s failed", method)
        return {"jsonrpc": "2.0", "id": rid,
                "error": {"code": -32603,
                          "message": f"internal error: {exc}"}}
