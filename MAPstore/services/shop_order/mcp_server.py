"""商城运营 MCP（JSON-RPC 2.0 over Streamable HTTP）。

这个适配器把订单域已经存在的**只读**经营事实以 MCP 工具形式提供给独立
Agent：经营总览、订单和履约异常、退款待办。它不开放支付凭据、买家完整
地址、任意数据库查询，或任何会改变订单/资金状态的操作。

认证与隔离：

* 复用平台 JWT；只有店铺 ``owner`` / ``admin`` 能使用运营工具；
* 已认证后切换到 Order 服务上下文，但每一条查询都强制以
  ``seller_tenant_id`` 过滤，兼容历史自营订单；
* 发货和退款只由订单权威 API 在其自身审批/资金门禁中执行。由于 MCP 请求
  目前没有可在订单端验证的一次性审批回执，写工具不会发布到 MCP；仅靠客户端
  元数据宣称 ``requires_approval`` 不足以形成安全边界。

挂载地址：``POST http://shop-order:8000/mcp``。
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import and_, case, func, or_, select

from MAPstore.runtime.auth import AuthContext, get_mcp_auth as get_auth
from MAPstore.backend.domain.commerce_order_models import (
    Order, OrderItem, RefundRequest, Shipment,
)
from MAPstore.core.database import get_db_for, set_service_context
from MAPstore.core.db_bindings import ORDER

log = logging.getLogger("shop_order.mcp")
router = APIRouter(prefix="/mcp", tags=["mcp"])
get_db_order = get_db_for(ORDER)

PROTOCOL_VERSION = "2025-03-26"
SERVER_INFO = {"name": "map-shop-mcp", "version": "1.0.0"}

_REVENUE_STATUSES = frozenset({
    "paid", "partially_shipped", "shipped", "delivered",
    "partially_refunded", "refunded",
})
_FULFILLMENT_QUEUE_STATUSES = frozenset({"paid", "partially_shipped"})


def _tool(name: str, description: str, properties: dict[str, Any], *,
          required: list[str] | None = None, risk: str = "low",
          requires_approval: bool = False, read_only: bool = True,
          destructive: bool = False) -> dict[str, Any]:
    """Return an MCP tool definition plus MAP's private safety metadata."""
    return {
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": properties,
            "required": required or [],
        },
        # Standard hints help generic MCP clients; the private metadata is
        # consumed by backend.app.runtime.mcp_client before it reaches an LLM.
        "annotations": {
            "readOnlyHint": read_only,
            "destructiveHint": destructive,
            "idempotentHint": read_only,
            "openWorldHint": False,
        },
        "_meta": {"map": {
            "risk": risk,
            "requires_approval": requires_approval,
        }},
    }


TOOLS = [
    _tool(
        "operations.overview",
        "读取店铺指定时间窗的真实订单、收入、退款与待履约汇总；金额单位为分。",
        {"days": {"type": "integer", "minimum": 1, "maximum": 365,
                  "description": "统计最近天数，默认 30"}},
    ),
    _tool(
        "orders.search",
        "按订单状态或订单号/买家邮箱关键字检索店铺订单。买家邮箱只以脱敏形式返回。",
        {
            "status": {"type": "string", "description": "订单状态过滤"},
            "query": {"type": "string", "description": "订单号或邮箱关键字"},
            "days": {"type": "integer", "minimum": 1, "maximum": 365,
                     "description": "仅看最近天数，默认 30"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 100,
                      "description": "最多返回条数，默认 20"},
        },
    ),
    _tool(
        "orders.get",
        "读取单笔订单的商品、金额、履约与退款状态。地址与邮箱均最小化脱敏。",
        {
            "order_id": {"type": "string"},
            "order_no": {"type": "string"},
        },
        required=[],
    ),
    _tool(
        "fulfillment.list_exceptions",
        "查询物流异常或退回包裹，返回订单号、承运商、运单与最新状态。",
        {"limit": {"type": "integer", "minimum": 1, "maximum": 100,
                   "description": "最多返回条数，默认 50"}},
    ),
    _tool(
        "refunds.list_pending",
        "查询待审核退款申请及关联订单、申请金额和原因。",
        {"limit": {"type": "integer", "minimum": 1, "maximum": 100,
                   "description": "最多返回条数，默认 50"}},
    ),
]


class RpcError(Exception):
    def __init__(self, code: int, message: str, http_status: int = 200):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _mask_email(value: str) -> str:
    local, marker, domain = (value or "").partition("@")
    if not marker:
        return ""
    visible = local[:1] if local else ""
    return f"{visible}***@{domain}"


def _seller_scope(tenant_id: str):
    """Seller ownership predicate, including the documented legacy fallback."""
    return or_(
        Order.seller_tenant_id == tenant_id,
        and_(Order.seller_tenant_id == "", Order.tenant_id == tenant_id),
    )


def _bounded_int(value: Any, *, default: int, lower: int,
                 upper: int) -> int:
    try:
        parsed = int(value if value is not None else default)
    except (TypeError, ValueError) as exc:
        raise RpcError(-32602, "integer argument is invalid") from exc
    return min(max(parsed, lower), upper)


async def _require_operator(request: Request, db) -> AuthContext:
    """Authenticate an operator and grant a strictly-filtered service read scope."""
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
    # Order rows are buyer-tenant scoped. Merchant operations need seller
    # visibility, so only after role validation use the service RLS context;
    # every ORM statement below includes _seller_scope(auth.tenant_id).
    await set_service_context(db)
    return auth


def _require_scope(auth: AuthContext, tool_name: str) -> None:
    """Enforce service-account capabilities; human shop admins remain allowed."""
    if auth.is_admin:
        return
    required = "commerce:read"
    if required not in set(auth.scopes):
        raise RpcError(-32001, f"agent token lacks required scope: {required}",
                       http_status=403)


def _order_summary(order: Order) -> dict[str, Any]:
    address = order.address if isinstance(order.address, dict) else {}
    return {
        "id": order.id,
        "order_no": order.order_no,
        "status": order.status,
        "currency": order.currency,
        "subtotal_cents": int(order.subtotal_cents or 0),
        "shipping_fee_cents": int(order.shipping_fee_cents or 0),
        "discount_cents": int(order.discount_cents or 0),
        "total_cents": int(order.total_cents or 0),
        "refunded_cents": int(order.refunded_cents or 0),
        "customer": {
            "email": _mask_email(order.guest_email),
            "country": str(address.get("country") or ""),
            "city": str(address.get("city") or ""),
        },
        "paid_at": _iso(order.paid_at),
        "created_at": _iso(order.created_at),
        "updated_at": _iso(order.updated_at),
    }


async def _overview(auth: AuthContext, db, args: dict[str, Any]) -> dict[str, Any]:
    days = _bounded_int(args.get("days"), default=30, lower=1, upper=365)
    since = datetime.utcnow() - timedelta(days=days)
    scope = _seller_scope(auth.tenant_id)
    row = (await db.execute(select(
        func.count(Order.id),
        func.coalesce(func.sum(case((Order.status.in_(_REVENUE_STATUSES),
                                    Order.total_cents), else_=0)), 0),
        func.coalesce(func.sum(case((Order.status.in_(_REVENUE_STATUSES),
                                    Order.refunded_cents), else_=0)), 0),
        func.coalesce(func.sum(case((Order.status.in_(_FULFILLMENT_QUEUE_STATUSES),
                                    1), else_=0)), 0),
        func.coalesce(func.sum(case((Order.status == "pending_payment", 1),
                                    else_=0)), 0),
    ).where(scope, Order.created_at >= since))).one()
    gross = int(row[1] or 0)
    refunded = int(row[2] or 0)
    return {
        "window_days": days,
        "orders": int(row[0] or 0),
        "gross_revenue_cents": gross,
        "refunded_cents": refunded,
        "net_revenue_cents": gross - refunded,
        "fulfillment_queue": int(row[3] or 0),
        "pending_payment": int(row[4] or 0),
    }


async def _search_orders(auth: AuthContext, db,
                         args: dict[str, Any]) -> dict[str, Any]:
    days = _bounded_int(args.get("days"), default=30, lower=1, upper=365)
    limit = _bounded_int(args.get("limit"), default=20, lower=1, upper=100)
    statement = select(Order).where(
        _seller_scope(auth.tenant_id),
        Order.created_at >= datetime.utcnow() - timedelta(days=days),
    )
    status = str(args.get("status") or "").strip()
    if status:
        statement = statement.where(Order.status == status)
    query = str(args.get("query") or "").strip()
    if query:
        needle = f"%{query}%"
        statement = statement.where(or_(
            Order.order_no.ilike(needle),
            Order.guest_email.ilike(needle),
        ))
    rows = (await db.scalars(statement.order_by(
        Order.created_at.desc()).limit(limit))).all()
    return {"items": [_order_summary(order) for order in rows]}


async def _get_order(auth: AuthContext, db,
                     args: dict[str, Any]) -> dict[str, Any]:
    order_id = str(args.get("order_id") or "").strip()
    order_no = str(args.get("order_no") or "").strip()
    if not order_id and not order_no:
        raise RpcError(-32602, "order_id or order_no is required")
    statement = select(Order).where(_seller_scope(auth.tenant_id))
    statement = statement.where(Order.id == order_id) if order_id else \
        statement.where(Order.order_no == order_no)
    order = await db.scalar(statement)
    if order is None:
        raise RpcError(-32002, "order not found")
    items = (await db.scalars(select(OrderItem).where(
        OrderItem.order_id == order.id).order_by(OrderItem.id))).all()
    shipments = (await db.scalars(select(Shipment).where(
        Shipment.order_id == order.id).order_by(Shipment.shipped_at.desc()))).all()
    return {
        **_order_summary(order),
        "items": [{
            "id": item.id,
            "product_id": item.product_id,
            "product_name": item.product_name,
            "variant_id": item.variant_id,
            "variant_sku": item.variant_sku,
            "qty": int(item.qty or 0),
            "shipped_qty": int(item.shipped_qty or 0),
            "refunded_qty": int(item.refunded_qty or 0),
            "unit_price_cents": int(item.unit_price_cents or 0),
        } for item in items],
        "shipments": [{
            "id": shipment.id,
            "carrier": shipment.carrier,
            "tracking_no": shipment.tracking_no,
            "status": shipment.status,
            "shipped_at": _iso(shipment.shipped_at),
            "delivered_at": _iso(shipment.delivered_at),
        } for shipment in shipments],
    }


async def _fulfillment_exceptions(auth: AuthContext, db,
                                  args: dict[str, Any]) -> dict[str, Any]:
    limit = _bounded_int(args.get("limit"), default=50, lower=1, upper=100)
    rows = (await db.execute(select(Shipment, Order.order_no, Order.status)
        .join(Order, Order.id == Shipment.order_id)
        .where(_seller_scope(auth.tenant_id),
               Shipment.status.in_(("exception", "returned")))
        .order_by(Shipment.shipped_at.desc()).limit(limit))).all()
    return {"shipments": [{
        "id": shipment.id,
        "order_id": shipment.order_id,
        "order_no": order_no,
        "order_status": order_status,
        "carrier": shipment.carrier,
        "tracking_no": shipment.tracking_no,
        "status": shipment.status,
        "shipped_at": _iso(shipment.shipped_at),
        "delivered_at": _iso(shipment.delivered_at),
    } for shipment, order_no, order_status in rows]}


async def _pending_refunds(auth: AuthContext, db,
                           args: dict[str, Any]) -> dict[str, Any]:
    limit = _bounded_int(args.get("limit"), default=50, lower=1, upper=100)
    rows = (await db.execute(select(RefundRequest, Order.order_no,
                                    Order.currency, Order.total_cents)
        .join(Order, Order.id == RefundRequest.order_id)
        .where(_seller_scope(auth.tenant_id), RefundRequest.status == "pending")
        .order_by(RefundRequest.created_at.asc()).limit(limit))).all()
    return {"refund_requests": [{
        "id": request.id,
        "order_id": request.order_id,
        "order_no": order_no,
        "currency": currency,
        "order_total_cents": int(total_cents or 0),
        "amount_cents": int(request.amount_cents or 0),
        "reason": request.reason,
        "created_at": _iso(request.created_at),
    } for request, order_no, currency, total_cents in rows]}


async def _handle_tool(auth: AuthContext, db, name: str,
                       args: dict[str, Any]) -> dict[str, Any]:
    _require_scope(auth, name)
    if name == "operations.overview":
        return await _overview(auth, db, args)
    if name == "orders.search":
        return await _search_orders(auth, db, args)
    if name == "orders.get":
        return await _get_order(auth, db, args)
    if name == "fulfillment.list_exceptions":
        return await _fulfillment_exceptions(auth, db, args)
    if name == "refunds.list_pending":
        return await _pending_refunds(auth, db, args)
    raise RpcError(-32602, f"unknown tool: {name}")


@router.post("")
async def rpc(request: Request, db=Depends(get_db_order)):
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"jsonrpc": "2.0", "id": None,
                             "error": {"code": -32700,
                                       "message": "parse error"}},
                            status_code=400)
    if body.get("jsonrpc") != "2.0" or not isinstance(body.get("method"), str):
        return JSONResponse({"jsonrpc": "2.0", "id": body.get("id"),
                             "error": {"code": -32600,
                                       "message": "invalid request"}},
                            status_code=400)
    method = body["method"]
    request_id = body.get("id")
    try:
        if method == "initialize":
            params = body.get("params") or {}
            return {"jsonrpc": "2.0", "id": request_id, "result": {
                "protocolVersion": params.get("protocolVersion", PROTOCOL_VERSION),
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
            }}
        if method == "notifications/initialized":
            return Response(status_code=202)
        if method == "tools/list":
            await _require_operator(request, db)
            return {"jsonrpc": "2.0", "id": request_id,
                    "result": {"tools": TOOLS}}
        if method == "tools/call":
            auth = await _require_operator(request, db)
            params = body.get("params") or {}
            name = str(params.get("name") or "")
            args = params.get("arguments") or {}
            if not isinstance(args, dict):
                raise RpcError(-32602, "tool arguments must be an object")
            result = await _handle_tool(auth, db, name, args)
            return {"jsonrpc": "2.0", "id": request_id, "result": {
                "content": [{"type": "text",
                             "text": json.dumps(result, ensure_ascii=False)}],
                "isError": False,
            }}
        raise RpcError(-32601, f"method not found: {method}")
    except RpcError as exc:
        return JSONResponse({"jsonrpc": "2.0", "id": request_id,
                             "error": {"code": exc.code,
                                       "message": exc.message}},
                            status_code=exc.http_status)
    except Exception as exc:  # noqa: BLE001
        log.exception("MCP %s failed", method)
        return {"jsonrpc": "2.0", "id": request_id,
                "error": {"code": -32603,
                          "message": "internal error"}}
