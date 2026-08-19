"""shop-erp 微服务 —— 一站式跨境电商运营服务（对标店小秘，Agent 化）。

九大模块，全部商户租户级（JWT + RLS 按 tenant_id 隔离）：
  1. 产品管理   /v1/erp/products*        （+ 图片聚合 / SKU 规格 / MinIO 图片上传）
  2. 库存管理   /v1/erp/warehouses · /inventory*
  3. 供应商     /v1/erp/suppliers*
  4. 智能采购   /v1/erp/purchase/*        （Agent 补货建议，失败降级规则）
  5. 数据采集   /v1/erp/collection/*      （Agent 解析商品字段，失败降级）
  6. 数据搬家   /v1/erp/migration/*
  7. 刊登上货   /v1/erp/listing/*         （Agent 生成 listing 文案，失败降级）
  8. 打单发货   /v1/erp/fulfillment/*
  9. 数据统计   /v1/erp/stats/*           （Agent 自然语言问数，失败降级）

设计要点：
- Agent 化：智能点经 MAPstore/services/shop_erp/erp_ai.py 调 LLM 网关，带灰度开关
  ERP_AI_ENABLED，任何失败降级规则/默认值，AI 不是单点故障。
- 订单（orders）属买家租户：打单发货用 service 会话（session_factory，
  is_service=true）跨租户读取，并按「商品归属本商户店铺」过滤，不破坏 RLS。
- ERP 出入库同步 Product / ProductVariant.stock（总可售 = 各仓 qty 之和）。
- 图片走 MinIO（object_storage），URL 为 /v1/erp/images/ 读取端点回源，
  无需公开对象存储域名，稳定可控；未来配 CDN 可平滑切换。
"""
import csv
import hashlib
import hmac
import io
import json
import logging
import math
import re
import time
import uuid as _uuid
from datetime import datetime, timedelta
from typing import Literal

from fastapi import (APIRouter, Depends, Header, HTTPException, Query, Request,
                     UploadFile)
from fastapi.responses import Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import Integer, String, cast, delete, func, or_, select, update

from app.analytics import service as analytics_service
from app.analytics.data_api import (data_api as analytics_data_api,
                                    shape_endpoint_response)
from app.api.deps import AuthContext, get_auth, require_role
from app.config import settings
from MAPstore.backend.domain.erp_models import (
    ErpAgentAction, ErpAgentApproval, ErpAgentMemory, ErpAgentRun,
    ErpCollectionTask,
    ErpFulfillmentBatch, ErpFulfillmentItem, ErpCarrier,
    ErpChannelListing, ErpInventory, ErpListingTask, ErpMigrationTask,
    ErpAuditEvent, ErpChannelConnection, ErpOutboxEvent,
    ErpProductExtra, ErpPurchaseInspection, ErpPurchaseReconciliation,
    ErpPurchaseReturn,
    ErpPurchaseShipment,
    ErpReplenishmentPlan,
    ErpSourceSnapshot,
    ErpSupplierFollowUpTask, ErpSupplierOffer, ErpSupplierOfferPrice,
    ErpSupplierWebhookEvent,
    ErpProductImage, ErpPurchaseItem, ErpPurchaseOrder, ErpStockMovement,
    ErpSupplier, ErpWarehouse, ErpWebsiteI18n, ErpWebsitePage,
    ErpWebsiteSeo, ErpWebsiteSite, ErpChannelStore,
    CrmContact, CrmInteraction, CrmTask,
)
from app.domain.models import (
    AgentDecision, AnalyticsEvent,
    Order, OrderItem, Product, ProductVariant,
    RefundRequest, SellerLedgerEntry, SellerPayout, SellerShop,
    Shipment, ShipmentItem, ShopCategory, ShopCoupon, TrackingEvent, User,
)
from app.infra.db import get_db_for, session_factory, session_for
from app.infra.db_bindings import CATALOG, ORDER
from app.infra.object_storage import object_storage
from app.infra.redis_client import redis_client
from app.infra.simple_cache import invalidate_prefix
from MAPstore.services.shop_common import platform_tenant_id
from MAPstore.services.shop_order import order_statemachine as osm
from MAPstore.services.shop_erp import erp_ai
from MAPstore.services.shop_erp import erp_pure as pure
from MAPstore.services.shop_erp.audit import record_audit
from MAPstore.services.shop_erp.agent_runtime import (
    _action, apply_source_update, start_source_import)
from MAPstore.services.shop_erp.events import enqueue_event, enqueue_price_changed
from MAPstore.services.shop_erp.stock_ops import InsufficientStockError, atomic_adjust_stock
from MAPstore.services.shop_erp.source_adapters import list_source_adapters
from MAPstore.services.shop_erp.connectors import get_connector, channel_kind

log = logging.getLogger("api.shop.erp")
router = APIRouter(prefix="/v1/erp", tags=["shop-erp"])
get_db_erp = get_db_for(CATALOG)
_erp_operator = require_role("owner", "admin", "operator", "manager")
_erp_admin = require_role("owner", "admin")
_SUPPLIER_CHANNELS = {"1688", "alibaba", "factory", "wholesaler"}

_IMAGE_MIME = {"image/png": ".png", "image/jpeg": ".jpg",
               "image/webp": ".webp", "image/gif": ".gif"}
_IMAGE_MAX = 2 * 1024 * 1024


def _now():
    return datetime.utcnow()


def _payment_due_at(terms: str) -> datetime | None:
    normalized = (terms or "").strip().lower()
    if not normalized:
        return None
    if "预付" in terms or "货到" in terms or "prepaid" in normalized:
        return _now()
    if normalized.startswith("net"):
        digits = "".join(char for char in normalized if char.isdigit())
        if digits:
            return _now() + timedelta(days=int(digits))
    return _now() + timedelta(days=30)


# ============================================================
# 内部工具
# ============================================================
async def _extra(db, tid: str, product_id: str) -> ErpProductExtra | None:
    return await db.scalar(select(ErpProductExtra).where(
        ErpProductExtra.tenant_id == tid,
        ErpProductExtra.product_id == product_id))


async def _best_supplier_offer(db, tid: str, product_id: str,
                               variant_id: str = ""):
    """按成本、交期、质量和历史准时率选择报价。"""
    rows = (await db.scalars(select(ErpSupplierOffer).where(
        ErpSupplierOffer.tenant_id == tid,
        ErpSupplierOffer.product_id == product_id,
        ErpSupplierOffer.variant_id == variant_id,
        ErpSupplierOffer.status == "active")
        .order_by(ErpSupplierOffer.landed_cost_cents,
                  ErpSupplierOffer.lead_time_days))).all()
    if not rows:
        return None, 0.0, "no active supplier offer"

    supplier_ids = {row.supplier_id for row in rows if row.supplier_id}
    history = []
    if supplier_ids:
        history = (await db.scalars(select(ErpPurchaseOrder).where(
            ErpPurchaseOrder.tenant_id == tid,
            ErpPurchaseOrder.supplier_id.in_(supplier_ids),
            ErpPurchaseOrder.status == "received",
            ErpPurchaseOrder.received_at.is_not(None)))).all()
    reliability: dict[str, list[int]] = {}
    for po in history:
        stats = reliability.setdefault(po.supplier_id, [0, 0])
        stats[0] += 1
        if not po.expected_at or po.received_at <= po.expected_at:
            stats[1] += 1

    return pure.pick_best_supplier_offer(rows, reliability)


async def _require_supplier(db, tid: str, supplier_id: str) -> None:
    if not supplier_id:
        return
    supplier = await db.scalar(select(ErpSupplier).where(
        ErpSupplier.tenant_id == tid,
        ErpSupplier.id == supplier_id,
        ErpSupplier.active.is_(True)))
    if not supplier:
        raise HTTPException(404, "supplier not found")


async def _ensure_extra(db, tid: str, product_id: str) -> ErpProductExtra:
    row = await _extra(db, tid, product_id)
    if row is None:
        row = ErpProductExtra(tenant_id=tid, product_id=product_id)
        db.add(row)
        await db.flush()
    return row


async def _default_warehouse(db, tid: str) -> str:
    wh = await db.scalar(select(ErpWarehouse).where(
        ErpWarehouse.tenant_id == tid, ErpWarehouse.is_default.is_(True),
        ErpWarehouse.active.is_(True)))
    if wh:
        return wh.id
    existing = await db.scalar(select(ErpWarehouse).where(
        ErpWarehouse.tenant_id == tid, ErpWarehouse.active.is_(True)))
    if existing:
        return existing.id
    db.add(ErpWarehouse(tenant_id=tid, name="默认仓", code="DEFAULT",
                        region="", is_default=True))
    await db.flush()
    return (await db.scalar(select(ErpWarehouse).where(
        ErpWarehouse.tenant_id == tid,
        ErpWarehouse.code == "DEFAULT"))).id


async def _require_active_warehouse(db, tid: str, warehouse_id: str) -> None:
    warehouse = await db.scalar(select(ErpWarehouse).where(
        ErpWarehouse.tenant_id == tid,
        ErpWarehouse.id == warehouse_id,
        ErpWarehouse.active.is_(True)))
    if not warehouse:
        raise HTTPException(404, "warehouse not found")


def _po_no(now: datetime) -> str:
    # 微秒截断只有 100k 个组合，批量创建时仍可能撞唯一键。
    return f"PO-{now.strftime('%Y%m%d')}-{_uuid.uuid4().hex[:8].upper()}"


# ============================================================
# 智能采购：再订货点（ROP）模型常量
# ============================================================
_PURCHASE_WINDOW_DAYS = 30       # 销量统计窗口
_PURCHASE_LEAD_TIME_DAYS = 7     # 采购提前期（供应商发货→入库，可由供应商扩展）
_PURCHASE_REVIEW_CYCLE_DAYS = 14  # 补货周期（两次下单之间的覆盖天数）
_PURCHASE_MOQ_STEP = 5           # 最小起订量取整步长


def _round_moq(x: float, step: int = _PURCHASE_MOQ_STEP) -> int:
    """向上取整到 MOQ 步长；<=0 返回 0。"""
    if x <= 0:
        return 0
    return max(step, math.ceil(x / step) * step)


# ============================================================
# 统计缓存（可选）：ERP_STATS_CACHE_TTL>0 且 Redis 可达时生效；
# 任何异常静默降级为「不缓存 / 不读缓存」，绝不阻断统计接口。
# ============================================================
async def _cache_get_json(key: str):
    if settings.ERP_STATS_CACHE_TTL <= 0:
        return None
    try:
        raw = await redis_client.get(key)
        return json.loads(raw) if raw else None
    except Exception:  # noqa: BLE001
        return None


async def _cache_set_json(key: str, value: dict):
    if settings.ERP_STATS_CACHE_TTL <= 0:
        return
    try:
        await redis_client.set(key, json.dumps(value, default=str),
                               ex=settings.ERP_STATS_CACHE_TTL)
    except Exception:  # noqa: BLE001
        pass


def _analytics_data_api_enabled() -> bool:
    """3I migration switch with 3A flag compatibility.

    The new switch defaults to Data API. The older flag remains a one-way
    force-on alias so existing deployments can roll forward without changing
    their environment configuration.
    """
    return bool(getattr(settings, "ANALYTICS_DATA_API_ENABLED", True)
                or settings.ANALYTICS_VIA_DORIS_ENABLED)


def _analytics_pg_fallback_enabled() -> bool:
    # Fail-loud by default; rollback to the old PG implementation is explicit.
    return bool(getattr(settings, "ANALYTICS_PG_FALLBACK_ENABLED", False))


def _ensure_endpoint_metric(name: str) -> None:
    """No-op compatibility hook; production keys come from Metric Registry.

    Endpoint code must not synthesize a second in-memory Authority. The
    function remains as a named seam for tests/adapters that explicitly inject
    a registry.
    """
    return None


async def _run_endpoint_data_api(metric: str, auth: AuthContext, db,
                                 legacy, *, dimensions=(), shaper=None):
    """Run a legacy source adapter behind the common Data API boundary."""
    _ensure_endpoint_metric(metric)
    if _analytics_data_api_enabled():
        try:
            # 3I3 endpoints use their registered ADS/DWS query directly. The
            # legacy callable below is only the explicit opt-in fallback.
            result = await analytics_data_api.query_async(
                metric, tenant_id=auth.tenant_id, env="prod",
                dimensions={"dimensions": tuple(dimensions), "_db": db})
            if shaper is None:
                return shape_endpoint_response(metric, result)
            return shaper(result)
        except Exception:
            if not _analytics_pg_fallback_enabled():
                raise
            log.warning("Data API metric=%s failed, explicit PG fallback", metric,
                        exc_info=True)
    return await legacy(auth, db)


# ============================================================
# 1. 产品管理（含图片聚合、ERP 扩展属性）
# ============================================================
@router.get("/categories")
async def list_categories(auth: AuthContext = Depends(get_auth),
                          db=Depends(get_db_erp)):
    """分类下拉（新建/搬家商品用）。"""
    rows = (await db.scalars(select(ShopCategory).where(
        ShopCategory.tenant_id == auth.tenant_id)
        .order_by(ShopCategory.sort_order, ShopCategory.name))).all()
    return {"categories": [{
        "id": c.id, "name": c.name,
        "names": getattr(c, "names", None) or {},
        "slug": c.slug,
        "parent_id": c.parent_id} for c in rows]}


class ChannelConnectionIn(BaseModel):
    provider: str = ""
    display_name: str = ""
    capabilities: dict = Field(default_factory=dict)
    config: dict = Field(default_factory=dict)


@router.get("/channels/connections")
async def list_channel_connections(auth: AuthContext = Depends(get_auth),
                                   db=Depends(get_db_erp)):
    rows = (await db.scalars(select(ErpChannelConnection).where(
        ErpChannelConnection.tenant_id == auth.tenant_id)
        .order_by(ErpChannelConnection.channel))).all()
    known = {r.channel for r in rows}
    out = [{
        "channel": r.channel, "provider": r.provider,
        "display_name": r.display_name, "status": r.status,
        "capabilities": r.capabilities, "last_sync_at": (
            r.last_sync_at.isoformat() if r.last_sync_at else None),
        "last_error": r.last_error} for r in rows]
    if "self" not in known:
        out.insert(0, {"channel": "self", "provider": "shared_database",
                       "display_name": "自有商店", "status": "connected",
                       "capabilities": {"catalog": True, "inventory": True,
                                         "orders": True, "fulfillment": True},
                       "last_sync_at": None, "last_error": ""})
    return {"connections": out}


@router.put("/channels/connections/{channel}")
async def upsert_channel_connection(channel: str, body: ChannelConnectionIn,
                                    auth: AuthContext = Depends(_erp_operator),
                                    db=Depends(get_db_erp)):
    channel = channel.strip().lower()
    if not channel or channel == "self":
        raise HTTPException(400, "self channel is managed by the platform")
    row = await db.scalar(select(ErpChannelConnection).where(
        ErpChannelConnection.tenant_id == auth.tenant_id,
        ErpChannelConnection.channel == channel))
    if row is None:
        row = ErpChannelConnection(tenant_id=auth.tenant_id, channel=channel)
        db.add(row)
    row.provider = body.provider.strip()
    row.display_name = body.display_name.strip() or channel
    # 密钥必须进入专用 secret manager，不接受普通 ERP JSON 持久化。
    row.config_json = {k: v for k, v in body.config.items()
                       if k not in {"token", "secret", "access_token",
                     "client_secret"}}
    row.status = "connected" if row.provider else "not_configured"
    row.last_error = "" if row.provider else "provider is required"
    capabilities = dict(body.capabilities)
    if channel in _SUPPLIER_CHANNELS:
        capabilities["supplier_follow_up"] = bool(
            row.status == "connected" and row.config_json.get("follow_up_url"))
    row.capabilities = capabilities
    if row.status == "connected":
        waiting = (await db.scalars(select(ErpSupplierFollowUpTask).where(
            ErpSupplierFollowUpTask.tenant_id == auth.tenant_id,
            ErpSupplierFollowUpTask.provider == channel,
            ErpSupplierFollowUpTask.status == "awaiting_connector"))).all()
        for task in waiting:
            task.status = "queued"
            task.available_at = _now()
            task.last_error = ""
    record_audit(db, auth, action="channel.connection.updated",
                 entity_type="channel", entity_id=channel,
                 after={"provider": row.provider, "status": row.status})
    await db.commit()
    return {"ok": True, "channel": channel, "status": row.status}


@router.post("/channels/connections/{channel}/sync")
async def request_channel_sync(channel: str,
                               auth: AuthContext = Depends(_erp_operator),
                               db=Depends(get_db_erp)):
    """触发某渠道同步：按渠道类别分发给对应连接器执行（不再是空事件）。

    - self：双向打通——库存一致性核对 + 商城订单回流
    - 供货源（1688/alibaba/factory/wholesaler）：拉取 offer → AI 选品入库
    - 其他/未配置：桩 no-op
    """
    channel = channel.strip().lower()
    connector = get_connector(channel)
    kind = channel_kind(channel)
    result: dict = {}
    last_error = ""
    try:
        if channel == "self":
            inv = await connector.sync_inventory(db=db, auth=auth)
            orders = await connector.pull_orders(db=db, auth=auth)
            result = {"inventory": inv.data, "orders": orders.data}
            status = "connected"
        elif kind == "supply":
            ing = await connector.ingest_offers(db=db, auth=auth)
            result = ing.data
            status = "connected"
        elif kind == "external":
            orders = await connector.pull_orders(db=db, auth=auth)
            inv = await connector.sync_inventory(db=db, auth=auth)
            result = {"orders": orders.data, "inventory": inv.data}
            status = "connected" if (orders.success and inv.success) else "error"
        else:
            stub = await connector.health(db=db, auth=auth)
            result = stub.data
            status = "connected"
    except Exception as ex:  # 连接器异常不阻断接口，记录到连接行
        log.warning("channel %s sync failed: %s", channel, ex)
        last_error = str(ex)[:200]
        status = "error"
        result = {"error": last_error}
    row = await db.scalar(select(ErpChannelConnection).where(
        ErpChannelConnection.tenant_id == auth.tenant_id,
        ErpChannelConnection.channel == channel))
    if row is not None:
        row.status = status
        row.last_sync_at = _now()
        row.last_error = last_error
        row.capabilities = dict(row.capabilities or {})
    record_audit(db, auth, action="channel.sync.requested",
                 entity_type="channel", entity_id=channel,
                 after={"status": status, "kind": kind, "result": result})
    await enqueue_event(
        db, tenant_id=auth.tenant_id, event_type="channel.sync.requested",
        idempotency_key=f"channel-sync:{auth.tenant_id}:{channel}:{_now().isoformat()}",
        aggregate_type="channel", aggregate_id=channel,
        payload={"channel": channel, "kind": kind, "status": status})
    await db.commit()
    return {"ok": True, "channel": channel, "status": status, "kind": kind,
            "result": result}


class SourceImportIn(BaseModel):
    source_channel: str
    external_product_id: str
    offer_id: str = ""
    seller_id: str = ""
    source_url: str = ""
    title: str = ""
    description: str = ""
    currency: str = "USD"
    price_cents: int = Field(default=0, ge=0)
    supplier_cost_cents: int = Field(default=0, ge=0)
    shipping_cost_cents: int = Field(default=0, ge=0)
    tax_cost_cents: int = Field(default=0, ge=0)
    fx_rate_to_usd: float = Field(default=1, gt=0)
    quality_score: float = Field(default=0, ge=0, le=5)
    moq: int = Field(default=1, ge=1)
    lead_time_days: int = Field(default=0, ge=0)
    available_qty: int = Field(default=0, ge=0)
    category_id: str = ""
    images: list[str] = Field(default_factory=list)
    certifications: list[dict] = Field(default_factory=list)
    battery: bool = False
    variants: list[dict] = Field(default_factory=list)
    idempotency_key: str = ""


def _agent_run_public(run: ErpAgentRun) -> dict:
    return {"id": run.id, "agent_type": run.agent_type,
            "status": run.status, "intent": run.intent,
            "plan": run.plan_json, "output": run.output_json,
            "error": run.error, "created_at": run.created_at.isoformat(),
            "duration_ms": run.duration_ms, "planner_used": run.planner_used,
            "fallback_used": run.fallback_used,
            "planner_meta": run.planner_meta,
            "started_at": run.started_at.isoformat() if run.started_at else None,
            "completed_at": (run.completed_at.isoformat()
                             if run.completed_at else None)}


@router.post("/agent/source-import")
async def agent_source_import(body: SourceImportIn,
                              auth: AuthContext = Depends(_erp_operator),
                              db=Depends(get_db_erp)):
    """导入供应源商品并生成待审批的自有 Shop 草稿。"""
    try:
        return await start_source_import(db, auth, body.model_dump())
    except ValueError as exc:
        raise HTTPException(422, str(exc))


@router.post("/agent/source-import/queue")
async def queue_agent_source_import(body: SourceImportIn,
                                    auth: AuthContext = Depends(_erp_operator),
                                    db=Depends(get_db_erp)):
    """异步排队导入；模型执行由 Outbox worker 完成。"""
    key = body.idempotency_key or (
        f"queued-source-import:{body.source_channel}:"
        f"{body.external_product_id}")
    existing = await db.scalar(select(ErpAgentRun).where(
        ErpAgentRun.tenant_id == auth.tenant_id,
        ErpAgentRun.idempotency_key == key))
    if existing:
        return {"run_id": existing.id, "status": existing.status}
    run = ErpAgentRun(
        tenant_id=auth.tenant_id, agent_type="source_import",
        status="queued", intent="Import and prepare a supplier product",
        idempotency_key=key, requested_by=auth.user_id,
        input_json=body.model_dump(), created_at=_now())
    db.add(run)
    await db.flush()
    await enqueue_event(
        db, tenant_id=auth.tenant_id,
        event_type="agent.source_import.requested",
        idempotency_key=f"agent-source-request:{run.id}",
        aggregate_type="agent_run", aggregate_id=run.id,
        payload={"run_id": run.id, **body.model_dump()})
    record_audit(db, auth, action="agent.source_import.queued",
                 entity_type="agent_run", entity_id=run.id,
                 after={"status": run.status})
    await db.commit()
    return {"run_id": run.id, "status": run.status}


@router.get("/agent/source-adapters")
async def agent_source_adapters(auth: AuthContext = Depends(get_auth)):
    return {"adapters": list_source_adapters()}


@router.get("/agent/source-offers")
async def list_agent_source_offers(source_channel: str | None = Query(None),
                                   product_id: str | None = Query(None),
                                   auth: AuthContext = Depends(get_auth),
                                   db=Depends(get_db_erp)):
    q = select(ErpSupplierOffer).where(
        ErpSupplierOffer.tenant_id == auth.tenant_id,
        ErpSupplierOffer.status == "active")
    if source_channel:
        q = q.where(ErpSupplierOffer.source_channel == source_channel)
    if product_id:
        q = q.where(ErpSupplierOffer.product_id == product_id)
    rows = (await db.scalars(q.order_by(ErpSupplierOffer.unit_cost_cents,
                                        ErpSupplierOffer.last_seen_at.desc())
                             .limit(200))).all()
    return {"offers": [{
        "id": o.id, "source_channel": o.source_channel,
        "seller_id": o.seller_id, "external_product_id": o.external_product_id,
        "offer_id": o.offer_id, "external_sku": o.external_sku,
        "product_id": o.product_id, "variant_id": o.variant_id,
        "title": o.title, "unit_cost_cents": o.unit_cost_cents,
        "shipping_cost_cents": o.shipping_cost_cents,
        "tax_cost_cents": o.tax_cost_cents,
        "landed_cost_cents": o.landed_cost_cents,
        "fx_rate_to_usd": o.fx_rate_to_usd,
        "currency": o.currency, "moq": o.moq,
        "lead_time_days": o.lead_time_days,
        "available_qty": o.available_qty, "quality_score": o.quality_score,
        "source_url": o.source_url,
        "last_seen_at": o.last_seen_at.isoformat()} for o in rows]}


@router.get("/agent/source-offers/{offer_id}/price-history")
async def source_offer_price_history(offer_id: str,
                                     auth: AuthContext = Depends(get_auth),
                                     db=Depends(get_db_erp)):
    offer = await db.scalar(select(ErpSupplierOffer).where(
        ErpSupplierOffer.tenant_id == auth.tenant_id,
        ErpSupplierOffer.id == offer_id))
    if not offer:
        raise HTTPException(404, "supplier offer not found")
    rows = (await db.scalars(select(ErpSupplierOfferPrice).where(
        ErpSupplierOfferPrice.tenant_id == auth.tenant_id,
        ErpSupplierOfferPrice.offer_id == offer_id)
        .order_by(ErpSupplierOfferPrice.captured_at.desc()).limit(100))).all()
    return {"offer_id": offer_id, "history": [{
        "unit_cost_cents": p.unit_cost_cents, "currency": p.currency,
        "source_hash": p.source_hash,
        "captured_at": p.captured_at.isoformat()} for p in rows]}


@router.get("/agent/source-snapshots")
async def list_agent_source_snapshots(source_channel: str | None = Query(None),
                                      auth: AuthContext = Depends(get_auth),
                                      db=Depends(get_db_erp)):
    q = select(ErpSourceSnapshot).where(
        ErpSourceSnapshot.tenant_id == auth.tenant_id)
    if source_channel:
        q = q.where(ErpSourceSnapshot.source_channel == source_channel)
    rows = (await db.scalars(q.order_by(ErpSourceSnapshot.captured_at.desc())
                             .limit(200))).all()
    return {"snapshots": [{
        "id": s.id, "source_channel": s.source_channel,
        "external_product_id": s.external_product_id,
        "offer_id": s.offer_id, "seller_id": s.seller_id,
        "source_url": s.source_url, "status": s.status,
        "product_id": s.product_id, "snapshot_hash": s.snapshot_hash,
        "captured_at": s.captured_at.isoformat()} for s in rows]}


@router.get("/agent/source-snapshots/{snapshot_id}/diff")
async def source_snapshot_diff(snapshot_id: str,
                               auth: AuthContext = Depends(get_auth),
                               db=Depends(get_db_erp)):
    current = await db.scalar(select(ErpSourceSnapshot).where(
        ErpSourceSnapshot.tenant_id == auth.tenant_id,
        ErpSourceSnapshot.id == snapshot_id))
    if not current:
        raise HTTPException(404, "source snapshot not found")
    previous = await db.scalar(select(ErpSourceSnapshot).where(
        ErpSourceSnapshot.tenant_id == auth.tenant_id,
        ErpSourceSnapshot.source_channel == current.source_channel,
        ErpSourceSnapshot.external_product_id == current.external_product_id,
        ErpSourceSnapshot.id != current.id)
        .order_by(ErpSourceSnapshot.captured_at.desc()))
    if not previous:
        return {"snapshot_id": current.id, "previous_id": None, "changes": {}}
    keys = ("title", "description", "price_cents", "supplier_cost_cents",
            "moq", "lead_time_days", "available_qty", "variants", "images")
    changes = {}
    for key in keys:
        before = previous.payload.get(key)
        after = current.payload.get(key)
        if before != after:
            changes[key] = {"before": before, "after": after}
    return {"snapshot_id": current.id, "previous_id": previous.id,
            "changes": changes}


@router.get("/agent/runs")
async def list_agent_runs(status: str | None = Query(None),
                          page: int = Query(1, ge=1),
                          page_size: int = Query(50, ge=1, le=200),
                          auth: AuthContext = Depends(get_auth),
                          db=Depends(get_db_erp)):
    q = select(ErpAgentRun).where(ErpAgentRun.tenant_id == auth.tenant_id)
    if status:
        q = q.where(ErpAgentRun.status == status)
    total = await db.scalar(select(func.count()).select_from(q.subquery()))
    rows = (await db.scalars(q.order_by(ErpAgentRun.created_at.desc())
                             .offset((page - 1) * page_size)
                             .limit(page_size))).all()
    return {"total": total, "page": page, "page_size": page_size,
            "runs": [_agent_run_public(r) for r in rows]}


@router.get("/agent/memories")
async def list_agent_memories(agent_type: str = "source_import",
                              scope_key: str | None = Query(None),
                              auth: AuthContext = Depends(_erp_admin),
                              db=Depends(get_db_erp)):
    q = select(ErpAgentMemory).where(
        ErpAgentMemory.tenant_id == auth.tenant_id,
        ErpAgentMemory.agent_type == agent_type)
    if scope_key:
        q = q.where(ErpAgentMemory.scope_key == scope_key)
    rows = (await db.scalars(q.order_by(ErpAgentMemory.created_at.desc())
                             .limit(200))).all()
    return {"memories": [{
        "id": m.id, "agent_type": m.agent_type,
        "scope_key": m.scope_key, "memory_type": m.memory_type,
        "importance": m.importance, "content": m.content_json,
        "created_at": m.created_at.isoformat()} for m in rows]}


async def _agent_metrics_legacy(auth: AuthContext = Depends(_erp_admin),
                                db=Depends(get_db_erp)):
    rows = (await db.execute(select(
        ErpAgentRun.agent_type, ErpAgentRun.status, func.count(),
        func.avg(ErpAgentRun.duration_ms),
        func.sum(func.cast(ErpAgentRun.fallback_used, Integer)),
    ).where(ErpAgentRun.tenant_id == auth.tenant_id)
        .group_by(ErpAgentRun.agent_type, ErpAgentRun.status))).all()
    return {"metrics": [{
        "agent_type": typ, "status": status, "runs": int(count),
        "avg_duration_ms": round(float(avg or 0), 2),
        "fallback_runs": int(fallback or 0),
    } for typ, status, count, avg, fallback in rows]}


@router.get("/agent/metrics")
async def agent_metrics(auth: AuthContext = Depends(_erp_admin),
                        db=Depends(get_db_erp)):
    return await _run_endpoint_data_api(
        "agent_metrics", auth, db, _agent_metrics_legacy,
        dimensions=("tenant", "env", "agent_type", "status"),
        shaper=lambda value: shape_endpoint_response("agent_metrics", value))


@router.get("/agent/runs/{run_id}")
async def agent_run_detail(run_id: str,
                           auth: AuthContext = Depends(get_auth),
                           db=Depends(get_db_erp)):
    run = await db.scalar(select(ErpAgentRun).where(
        ErpAgentRun.tenant_id == auth.tenant_id, ErpAgentRun.id == run_id))
    if not run:
        raise HTTPException(404, "agent run not found")
    actions = (await db.scalars(select(ErpAgentAction).where(
        ErpAgentAction.tenant_id == auth.tenant_id,
        ErpAgentAction.run_id == run_id)
        .order_by(ErpAgentAction.created_at))).all()
    approvals = (await db.scalars(select(ErpAgentApproval).where(
        ErpAgentApproval.tenant_id == auth.tenant_id,
        ErpAgentApproval.run_id == run_id))).all()
    return {"run": _agent_run_public(run), "actions": [{
        "id": a.id, "tool": a.tool_name, "risk": a.risk_level,
        "status": a.status, "requires_approval": a.requires_approval,
        "input": a.input_json, "output": a.output_json, "error": a.error,
    } for a in actions], "approvals": [{
        "id": a.id, "action_id": a.action_id, "status": a.status,
        "requested_by": a.requested_by, "reviewed_by": a.reviewed_by,
        "reason": a.reason,
    } for a in approvals]}


@router.post("/agent/runs/{run_id}/approve")
async def approve_agent_run(run_id: str,
                            auth: AuthContext = Depends(_erp_admin),
                            db=Depends(get_db_erp)):
    run = await db.scalar(select(ErpAgentRun).where(
        ErpAgentRun.tenant_id == auth.tenant_id, ErpAgentRun.id == run_id))
    if not run or run.status != "awaiting_approval":
        raise HTTPException(409, "agent run is not awaiting approval")
    approval = await db.scalar(select(ErpAgentApproval).where(
        ErpAgentApproval.tenant_id == auth.tenant_id,
        ErpAgentApproval.run_id == run_id,
        ErpAgentApproval.status == "pending"))
    if not approval:
        raise HTTPException(409, "approval is not pending")
    action = await db.get(ErpAgentAction, approval.action_id)
    if not action:
        raise HTTPException(422, "agent action not found")
    if action.tool_name == "fulfillment.recover":
        recover_result = pure.build_fulfillment_recover_result(run.output_json)
        approval.status = "approved"
        approval.reviewed_by = auth.user_id
        approval.reviewed_at = _now()
        action.status = "succeeded"
        action.output_json = recover_result["action_output"]
        action.completed_at = _now()
        run.status = "completed"
        run.completed_at = _now()
        run.output_json = recover_result["run_output"]
        record_audit(db, auth, action="agent.fulfillment.recovery.approved",
                     entity_type="agent_run", entity_id=run.id,
                     after=run.output_json)
        await db.commit()
        return _agent_run_public(run)
    if action.tool_name == "purchase.follow_up":
        po_id = str((action.input_json or {}).get("po_id", ""))
        approval.status = "approved"
        approval.reviewed_by = auth.user_id
        approval.reviewed_at = _now()
        action.status = "succeeded"
        action.output_json = {"follow_up": True}
        action.completed_at = _now()
        run.status = "completed"
        run.completed_at = _now()
        run.output_json = {**(run.output_json or {}),
                           "approved_for_follow_up": True}
        follow_up_payload = {"run_id": run.id, "po_id": po_id}
        if po_id:
            po = await db.scalar(select(ErpPurchaseOrder).where(
                ErpPurchaseOrder.tenant_id == auth.tenant_id,
                ErpPurchaseOrder.id == po_id))
            if po:
                po.note = (f"{po.note}\n[agent] supplier follow-up approved"
                           ).strip()
                follow_up_payload.update({"po_no": po.po_no,
                                          "supplier_id": po.supplier_id})
        await enqueue_event(
            db, tenant_id=auth.tenant_id,
            event_type="purchase.delivery_follow_up.requested",
            idempotency_key=f"purchase-follow-up:{run.id}",
            aggregate_type="purchase_order", aggregate_id=po_id,
            payload=follow_up_payload)
        from MAPstore.services.shop_erp.supplier_follow_up import ensure_follow_up_task
        await ensure_follow_up_task(
            db, tenant_id=auth.tenant_id, run_id=run.id,
            purchase_order_id=po_id,
            supplier_id=follow_up_payload.get("supplier_id", ""),
            request_json=follow_up_payload)
        record_audit(db, auth, action="agent.purchase.follow_up.approved",
                     entity_type="agent_run", entity_id=run.id,
                     after={"po_id": po_id})
        await db.commit()
        return _agent_run_public(run)
    if run.agent_type == "distribution":
        # 批量审批：逐个 listing.publish 动作上架到目标渠道
        approval.status = "approved"
        approval.reviewed_by = auth.user_id
        approval.reviewed_at = _now()
        action.status = "succeeded"
        action.completed_at = _now()
        items = (run.plan_json or {}).get("items", [])
        published: list[str] = []
        failed: list[dict] = []
        for it in items:
            pid = str(it.get("product_id") or "")
            ch = str(it.get("channel") or "self")
            if not pid:
                continue
            try:
                if ch == "self":
                    await _create_listing_task(
                        ListingCreate(product_id=pid, action="publish"), auth, db)
                else:
                    conn = get_connector(ch)
                    res = await conn.publish_product(
                        db=db, auth=auth, product_id=pid, channel=ch)
                    if not res.success:
                        raise RuntimeError(res.error or "publish failed")
                published.append(pid)
            except Exception as ex:  # noqa: BLE001 —— 单件失败记入明细，不中断整体
                log.warning("distribute publish %s -> %s failed: %s", pid, ch, ex)
                failed.append({"product_id": pid, "channel": ch,
                               "error": str(ex)[:500]})
        run.status = "failed" if failed else "completed"
        run.completed_at = _now()
        run.output_json = {**(run.output_json or {}),
                           "published": published, "failed": failed}
        run.error = ("; ".join(
            f"{f['product_id'][:8]}@{f['channel']}: {f['error']}"
            for f in failed))[:2000] if failed else ""
        record_audit(db, auth, action="agent.distribution.approved",
                     entity_type="agent_run", entity_id=run.id,
                     after={"published": published, "failed": failed})
        await db.commit()
        return _agent_run_public(run)
    product_id = (run.output_json or {}).get("product_id", "")
    if not product_id:
        product_id = (action.input_json or {}).get("product_id", "")
    if not product_id:
        raise HTTPException(422, "agent plan is incomplete")
    approval.status = "approved"
    approval.reviewed_by = auth.user_id
    approval.reviewed_at = _now()
    action.status = "approved"
    run.status = "executing"
    if action.tool_name == "purchase.create_draft":
        stock = int((run.output_json or {}).get("available_stock", 0))
        safety = int((run.output_json or {}).get("safety_stock", 0))
        qty = pure.calc_replenishment_qty(stock, safety)
        variant_id = str((run.output_json or {}).get("variant_id", ""))
        offer, score, supplier_reason = await _best_supplier_offer(
            db, auth.tenant_id, product_id, variant_id)
        plan = ErpReplenishmentPlan(
            tenant_id=auth.tenant_id, product_id=product_id,
            variant_id=variant_id, status="draft",
            recommended_qty=qty, available_stock=stock,
            reorder_point=safety, supplier_offer_id=offer.id if offer else "",
            supplier_score=score, supplier_reason=supplier_reason,
            reason="自动库存事件触发的补货计划")
        db.add(plan)
        await db.flush()
        action.status = "succeeded"
        action.output_json = {"plan_id": plan.id, "recommended_qty": qty}
        action.completed_at = _now()
        run.status = "completed"
        run.completed_at = _now()
        run.output_json = {**(run.output_json or {}),
                           "plan_id": plan.id, "recommended_qty": qty}
        record_audit(db, auth, action="agent.replenishment.approved",
                     entity_type="agent_run", entity_id=run.id,
                     after={"plan_id": plan.id, "recommended_qty": qty})
        await db.commit()
        return _agent_run_public(run)
    if str((run.output_json or {}).get("operation", "")) == "proposed_update":
        try:
            await apply_source_update(db, auth, run)
        except ValueError as exc:
            raise HTTPException(422, str(exc))
    await db.commit()
    try:
        listing_action = ("update" if str((run.output_json or {}).get(
            "operation", "")) == "proposed_update" else "publish")
        result = await _create_listing_task(
            ListingCreate(product_id=product_id, action=listing_action),
            auth, db)
    except Exception as exc:  # noqa: BLE001
        run = await db.scalar(select(ErpAgentRun).where(
            ErpAgentRun.tenant_id == auth.tenant_id,
            ErpAgentRun.id == run_id))
        if run:
            run.status = "failed"
            run.error = str(exc)[:2000]
            await db.commit()
        raise
    run = await db.scalar(select(ErpAgentRun).where(
        ErpAgentRun.tenant_id == auth.tenant_id, ErpAgentRun.id == run_id))
    action = await db.get(ErpAgentAction, approval.action_id)
    run.status = "completed"
    run.completed_at = _now()
    run.output_json = {**(run.output_json or {}), "listing": result}
    action.status = "succeeded"
    action.output_json = result
    action.completed_at = _now()
    record_audit(db, auth, action="agent.run.approved",
                 entity_type="agent_run", entity_id=run.id,
                 after={"product_id": product_id, "status": run.status})
    await db.commit()
    return _agent_run_public(run)


async def _capture_rejection_eval_case(tenant_id: str, decision_id: str,
                                       reason: str, snapshot: dict) -> None:
    """把驳回样本写进平台域的 ``eval_cases``（二期批次 A · N3）。

    **必须另开平台会话**：``eval_cases`` 绑 PLATFORM，而本端点跑在 ERP 的
    ``get_db_erp``（CATALOG）会话上；用后者写，分库那天这行就落进没有这张表
    的库。同族的 ``usage_records`` 也是这么改的（erp_ai._record_token_usage）。

    **调用时机在 ERP 事务提交之后**：``decision_id`` 指向 agent_decisions，
    先有决策才谈得上引用它；反过来先写样本、ERP 再回滚，就留下一条指向不存在
    决策的孤儿样本，而这类脏数据要等到批次 F 训练时才会暴露。

    代价是丢样本的可能：决策已提交、样本写失败时不回滚、也不让请求变红——
    驳回动作本身已经生效，报错会让管理员重试并撞上 409。改记 error 级日志，
    让它可被告警发现，而不是把一次成功的审批变成失败。
    """
    from app.infra.db import session_for
    from app.infra.db_bindings import PLATFORM
    from agent.intelligence.eval_registry.capture import capture_rejection_case
    try:
        async with session_for(PLATFORM) as pdb:
            # 3B0-2 委托切换：双写旧 eval_cases（字段级不变）+ 新
            # eval_registry_cases，弃用封口在 3B 出口（plan §3.3）。
            await capture_rejection_case(
                pdb, tenant_id=tenant_id, decision_id=decision_id,
                reason=reason, snapshot=snapshot)
            await pdb.commit()
    except Exception:  # noqa: BLE001 —— 样本捕获失败不改变审批结论
        log.exception("rejection eval case capture failed decision=%s",
                      decision_id)


@router.post("/agent/runs/{run_id}/reject")
async def reject_agent_run(run_id: str, reason: str = "",
                           auth: AuthContext = Depends(_erp_admin),
                           db=Depends(get_db_erp)):
    run = await db.scalar(select(ErpAgentRun).where(
        ErpAgentRun.tenant_id == auth.tenant_id, ErpAgentRun.id == run_id))
    if not run or run.status != "awaiting_approval":
        raise HTTPException(409, "agent run is not awaiting approval")
    approval = await db.scalar(select(ErpAgentApproval).where(
        ErpAgentApproval.tenant_id == auth.tenant_id,
        ErpAgentApproval.run_id == run_id,
        ErpAgentApproval.status == "pending"))
    if approval:
        approval.status = "rejected"
        approval.reviewed_by = auth.user_id
        approval.reason = reason[:2000]
        approval.reviewed_at = _now()
    run.status = "rejected"
    run.error = reason[:2000]
    record_audit(db, auth, action="agent.run.rejected",
                 entity_type="agent_run", entity_id=run.id,
                 after={"reason": reason[:2000]})
    # 二期批次 A · N3：驳回样本自动捕获。人工驳回是最高质量的负样本
    # （docs/phase2/batch0-plan.md §3），批次 F 的 Eval Harness 落地前先不丢。
    decision = AgentDecision(
        tenant_id=auth.tenant_id, agent_type=run.agent_type,
        domain="commerce", source="erp_dispatch", run_id=run.id,
        # 现有 ERP agent 早于 Playbook 引擎（批次 F），没有真实剧本版本可记。
        # 用 legacy: 前缀显式标记来源，等引擎上线后能一眼分出「引擎前的样本」，
        # 而不是留空让将来分不清是缺数据还是真的没有剧本。
        playbook_id=f"legacy:{run.agent_type}",
        attribution_method="holdout",
        hypothesis=run.intent, action=run.agent_type,
        status="rejected", rejected_reason=reason[:2000],
        decided_by=auth.user_id,
        snapshot_json={"input": run.input_json, "plan": run.plan_json,
                      "output": run.output_json},
        decided_at=_now())
    db.add(decision)
    await db.flush()  # 拿到 decision.id，eval_cases.decision_id 要关联它
    # input_snapshot 必须自包含（反序列化后不得触发外部读取，
    # docs/phase2/batch0-plan.md §3.2）：这里的键对应 signals/memory_hits/
    # objective/available_tools/playbook/clock，但批次 A 还没有真实的信号
    # 快照/记忆检索/剧本引擎，如实留空，把当下唯一拿得到的上下文
    # （ERP run 的 input/plan/output）存进 legacy 键，不假装有批次 F 才有的数据。
    snapshot = {
        "signals": {}, "memory_hits": [], "objective": {},
        "available_tools": [], "playbook": {"id": decision.playbook_id,
                                            "version": 0},
        "clock": _now().isoformat(),
        "legacy_erp_context": {"input": run.input_json,
                               "plan": run.plan_json,
                               "output": run.output_json},
    }
    decision_id = decision.id
    await db.commit()
    await _capture_rejection_eval_case(auth.tenant_id, decision_id,
                                       reason[:2000], snapshot)
    return _agent_run_public(run)


# ============================================================
# 渠道分发（AI 生成 listing → 人工审批闸 → 铺货）
# ============================================================
class DistributionRunIn(BaseModel):
    product_ids: list[str] = Field(default_factory=list)
    channel: str = "self"
    langs: list[str] = Field(default_factory=lambda: ["en"])
    only_inactive: bool = True          # 默认只铺未上架商品
    from_source_channel: str = ""       # 仅取某供货源导入的商品


@router.post("/distribution/run")
async def run_distribution(body: DistributionRunIn,
                            auth: AuthContext = Depends(_erp_operator),
                            db=Depends(get_db_erp)):
    """AI 铺货分发（全自治 + 人工审批闸）。

    选取源（指定/未上架/供货源导入的商品）→ 逐件 AI 生成 listing 文案 →
    产出待发布计划（status=awaiting_approval，每个商品一个 listing.publish 审批动作）。
    人工审批后由现有 /agent/runs/{id}/approve 处理 → 上架到目标渠道
    （self 即自有商城；其他渠道由对应连接器执行）。
    """
    tid = auth.tenant_id
    channel = body.channel.strip().lower() or "self"
    connector = get_connector(channel)
    stmt = select(Product).where(Product.tenant_id == tid)
    if body.product_ids:
        stmt = stmt.where(Product.id.in_(body.product_ids))
    if body.only_inactive:
        stmt = stmt.where(Product.active.is_(False))
    if body.from_source_channel:
        stmt = stmt.join(
            ErpProductExtra,
            ErpProductExtra.product_id == Product.id).where(
            ErpProductExtra.source_channel == body.from_source_channel)
    prods = (await db.scalars(stmt)).all()
    if not prods:
        return {"run_id": None, "status": "empty", "items": 0,
                "message": "no products matched for distribution"}
    run = ErpAgentRun(
        tenant_id=tid, agent_type="distribution", status="awaiting_approval",
        intent="AI 生成 listing 并铺货到渠道（需人工审批）",
        requested_by=auth.user_id, input_json=body.model_dump(),
        created_at=_now())
    db.add(run)
    await db.flush()
    items: list[dict] = []
    for p in prods:
        cat_name = ""
        if p.category_id:
            cat = await db.scalar(select(ShopCategory).where(
                ShopCategory.tenant_id == tid,
                ShopCategory.id == p.category_id))
            cat_name = cat.name if cat else ""
        ai = await erp_ai.generate_listing_text(
            tid, db, p.name, cat_name,
            {"price": p.price_cents, "stock": p.stock},
            lang=(body.langs[0] if body.langs else "en"))
        title = (ai.get("title") if ai and ai.get("title") else p.name)
        items.append({"product_id": p.id, "title": title, "channel": channel})
        action = ErpAgentAction(
            tenant_id=tid, run_id=run.id, tool_name="listing.publish",
            risk_level="medium", status="proposed", requires_approval=True,
            idempotency_key=f"{run.id}:listing.publish:{p.id}",
            input_json={"product_id": p.id, "channel": channel},
            started_at=_now(), completed_at=_now())
        db.add(action)
        await db.flush()
        db.add(ErpAgentApproval(
            tenant_id=tid, run_id=run.id, action_id=action.id,
            status="pending", requested_by=auth.user_id))
    run.plan_json = {"items": items, "channel": channel, "langs": body.langs}
    run.output_json = {"items": len(items), "channel": channel}
    record_audit(db, auth, action="distribution.run.created",
                 entity_type="agent_run", entity_id=run.id,
                 after=run.plan_json)
    await db.commit()
    return {"run_id": run.id, "status": run.status, "items": len(items),
            "channel": channel}


class ProductCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    price_cents: int = Field(default=0, ge=0)
    currency: str = "USD"
    category_id: str = ""
    description: str = ""
    image_url: str = ""
    names: dict = Field(default_factory=dict)          # 多语言 {locale: 名}
    descriptions: dict = Field(default_factory=dict)
    option_names: list[str] = Field(default_factory=list)  # 规格维度 ["Size","Color"]
    weight_g: int = Field(default=0, ge=0)
    stock: int = Field(default=0, ge=0)
    safety_stock: int = Field(default=5, ge=0)
    # ERP 扩展
    barcode: str = ""
    purchase_price_cents: int = Field(default=0, ge=0)
    supplier_id: str = ""
    active: bool = True            # False 为草稿（不校验上架条件）
    slug: str | None = None


async def _set_product_slug(db, p: Product, slug: str | None = None) -> None:
    from MAPstore.services.shop_catalog.api import allocate_product_slug
    p.slug = await allocate_product_slug(
        db, p.tenant_id, p.name, slug=slug, exclude_id=getattr(p, "id", None))


def _validate_listing_ready(*, name: str, price_cents: int,
                            category_id: str, active: bool) -> None:
    """上架前置校验：售价与分类为硬性条件；草稿不校验。"""
    if not active:
        return
    if price_cents <= 0:
        raise HTTPException(422, "上架商品必须填写售价（大于 0）")
    if not (category_id or "").strip():
        raise HTTPException(422, "上架商品必须选择分类")


async def _default_warehouse_or_none(db, tid: str) -> str:
    """取租户默认仓；未启用仓库（无默认仓）返回空串。"""
    return (await db.scalar(select(ErpWarehouse.id).where(
        ErpWarehouse.tenant_id == tid,
        ErpWarehouse.is_default.is_(True),
        ErpWarehouse.active.is_(True)))) or ""


@router.post("/products")
async def create_product(body: ProductCreate,
                         auth: AuthContext = Depends(_erp_operator),
                         db=Depends(get_db_erp)):
    """新建商品：active=True 需通过上架校验（售价>0 且有分类），
    否则 422；active=False 存为草稿。同时写入 ERP 扩展属性。"""
    tid = auth.tenant_id
    await _require_supplier(db, tid, body.supplier_id)
    _validate_listing_ready(name=body.name, price_cents=body.price_cents,
                            category_id=body.category_id, active=body.active)
    wid = await _default_warehouse_or_none(db, tid) if body.stock > 0 else ""
    p = Product(tenant_id=tid, name=body.name, description=body.description,
                image_url=body.image_url,
                names=body.names, descriptions=body.descriptions,
                price_cents=body.price_cents, currency=body.currency,
                stock=0 if wid else body.stock, safety_stock=body.safety_stock,
                weight_g=body.weight_g, category_id=body.category_id,
                option_names=body.option_names, active=body.active)
    await _set_product_slug(db, p, body.slug)
    db.add(p)
    await db.flush()
    if body.stock > 0 and wid:
        try:
            await atomic_adjust_stock(db, tid, wid, p.id, "",
                                      body.stock, "in",
                                      "商品创建初始库存", by=auth.user_id)
        except InsufficientStockError as e:
            raise HTTPException(409, str(e))
    e = await _ensure_extra(db, tid, p.id)
    e.barcode = body.barcode
    e.purchase_price_cents = body.purchase_price_cents
    e.supplier_id = body.supplier_id
    await enqueue_event(db, tenant_id=tid, event_type="product.created",
                        idempotency_key=f"product:{p.id}:created",
                        aggregate_type="product", aggregate_id=p.id,
                        payload={"product_id": p.id, "active": p.active})
    await db.commit()
    await invalidate_prefix(f"cat:list:{tid}|")
    await invalidate_prefix("cat:tree:")
    return {"ok": True, "id": p.id}


async def _product_metrics(db, tid: str, product_ids: list[str]) -> dict:
    """聚合列表所需的运营指标：近30日销量 / 在途采购量 / 刊登状态。

    仅查 ERP 自有表（tenant 隔离），避免跨域租户语义混乱。
    """
    if not product_ids:
        return {}
    cutoff = _now() - timedelta(days=30)
    # 近30日销量：发货出库流水（out / fulfill_out）
    sales_rows = (await db.execute(
        select(ErpStockMovement.product_id,
               func.coalesce(func.sum(ErpStockMovement.qty), 0))
        .where(ErpStockMovement.tenant_id == tid,
               ErpStockMovement.product_id.in_(product_ids),
               ErpStockMovement.type.in_(["out", "fulfill_out"]),
               ErpStockMovement.created_at >= cutoff)
        .group_by(ErpStockMovement.product_id))).all()
    sales = {pid: int(q) for pid, q in sales_rows}
    # 在途采购量：采购单 issued/partial 中尚未收货的部分
    po_subq = select(ErpPurchaseOrder.id).where(
        ErpPurchaseOrder.tenant_id == tid,
        ErpPurchaseOrder.status.in_(["issued", "partial"]))
    it_rows = (await db.execute(
        select(ErpPurchaseItem.product_id,
               func.coalesce(func.sum(ErpPurchaseItem.qty - ErpPurchaseItem.received_qty), 0))
        .where(ErpPurchaseItem.tenant_id == tid,
               ErpPurchaseItem.purchase_order_id.in_(po_subq),
               ErpPurchaseItem.product_id.in_(product_ids))
        .group_by(ErpPurchaseItem.product_id))).all()
    transit = {pid: int(q) for pid, q in it_rows}
    # 刊登状态：取各渠道最高优先级状态（published > draft > error）
    listing_rows = (await db.execute(
        select(ErpChannelListing.product_id, ErpChannelListing.status)
        .where(ErpChannelListing.tenant_id == tid,
               ErpChannelListing.product_id.in_(product_ids)))).all()
    rank = {"published": 3, "draft": 2, "error": 1}
    listing: dict[str, str] = {}
    for pid, st in listing_rows:
        cur = listing.get(pid)
        if cur is None or rank.get(st, 0) > rank.get(cur, 0):
            listing[pid] = st
    return {pid: {"sales_30d": sales.get(pid, 0),
                  "in_transit": transit.get(pid, 0),
                  "listing_status": listing.get(pid, "not_listed")}
            for pid in product_ids}


def _replenishment(stock: int, safety: int, sales_30d: int) -> str:
    """补货紧急度：库存触及安全线即高危；低于安全线2倍或销量逼近库存为中；否则低。"""
    if stock <= safety:
        return "high"
    if stock <= safety * 2 or (sales_30d > 0 and stock <= sales_30d * 1.5):
        return "mid"
    return "low"


@router.get("/products")
async def list_products(keyword: str | None = Query(None),
                        category_id: str | None = Query(None),
                        supplier_id: str | None = Query(None),
                        active: bool | None = Query(None),
                        low_stock_only: bool = Query(False),
                        page: int = Query(1, ge=1),
                        page_size: int = Query(20, ge=1, le=100),
                        auth: AuthContext = Depends(get_auth),
                        db=Depends(get_db_erp)):
    tid = auth.tenant_id
    q = select(Product).where(Product.tenant_id == tid)
    if keyword:
        q = q.where(Product.name.ilike(f"%{keyword}%"))
    if category_id:
        q = q.where(Product.category_id == category_id)
    if supplier_id:
        sub = select(ErpProductExtra.product_id).where(
            ErpProductExtra.tenant_id == tid,
            ErpProductExtra.supplier_id == supplier_id)
        q = q.where(Product.id.in_(sub))
    if active is not None:
        q = q.where(Product.active == active)
    if low_stock_only:
        q = q.where(Product.stock <= Product.safety_stock)
    total = await db.scalar(select(func.count()).select_from(q.subquery()))
    rows = (await db.scalars(q.order_by(Product.created_at.desc())
                             .offset((page - 1) * page_size)
                             .limit(page_size))).all()
    extras = {e.product_id: e for e in
              (await db.scalars(select(ErpProductExtra).where(
                  ErpProductExtra.tenant_id == tid,
                  ErpProductExtra.product_id.in_([p.id for p in rows])))).all()}
    suppliers = {s.id: s.name for s in
                 (await db.scalars(select(ErpSupplier).where(
                     ErpSupplier.tenant_id == tid))).all()}
    metrics = await _product_metrics(db, tid, [p.id for p in rows])
    out = []
    for p in rows:
        e = extras.get(p.id)
        out.append({
            "id": p.id, "name": p.name, "category_id": p.category_id,
            "price_cents": p.price_cents, "currency": p.currency,
            "stock": p.stock, "reserved_stock": p.reserved_stock,
            "safety_stock": p.safety_stock,
            "active": p.active, "image_url": p.image_url,
            "weight_g": p.weight_g, "description": p.description,
            "barcode": e.barcode if e else "",
            "purchase_price_cents": e.purchase_price_cents if e else 0,
            "supplier_name": suppliers.get(e.supplier_id, "") if e else "",
            "source_channel": e.source_channel if e else "self",
            "sales_30d": metrics.get(p.id, {}).get("sales_30d", 0),
            "in_transit": metrics.get(p.id, {}).get("in_transit", 0),
            "listing_status": metrics.get(p.id, {}).get("listing_status", "not_listed"),
            "replenishment": _replenishment(p.stock, p.safety_stock,
                                            metrics.get(p.id, {}).get("sales_30d", 0)),
        })
    return {"total": total, "page": page, "items": out}


class ProductUpdate(BaseModel):
    name: str | None = None
    price_cents: int | None = Field(default=None, ge=0)
    currency: str | None = None
    category_id: str | None = None
    description: str | None = None
    weight_g: int | None = Field(default=None, ge=0)
    stock: int | None = Field(default=None, ge=0)
    safety_stock: int | None = Field(default=None, ge=0)
    active: bool | None = None
    names: dict | None = None            # 多语言 {locale: 名}（合并写）
    descriptions: dict | None = None     # 多语言 {locale: 描述}（合并写）
    slug: str | None = None


@router.put("/products/{product_id}")
async def update_product(product_id: str, body: ProductUpdate,
                         auth: AuthContext = Depends(_erp_operator),
                         db=Depends(get_db_erp)):
    """编辑商品基本信息（部分字段更新）；写路径发事件并失效前台缓存。"""
    tid = auth.tenant_id
    p = await _product_or_404(db, tid, product_id)
    patch = body.model_dump(exclude_unset=True)
    names_patch = patch.pop("names", None)
    desc_patch = patch.pop("descriptions", None)
    stock_new = patch.pop("stock", None)
    explicit_slug = patch.pop("slug", None)
    if names_patch:
        merged_names = dict(p.names or {})
        merged_names.update(names_patch)
        p.names = merged_names
    if desc_patch:
        merged_desc = dict(p.descriptions or {})
        merged_desc.update(desc_patch)
        p.descriptions = merged_desc
    for field, value in patch.items():
        setattr(p, field, value)
    p.updated_at = _now()
    if stock_new is not None and stock_new != p.stock:
        wid = await _default_warehouse_or_none(db, tid)
        if wid:
            try:
                await atomic_adjust_stock(db, tid, wid, product_id, "",
                                          int(stock_new) - int(p.stock),
                                          "adjust", "编辑商品库存",
                                          by=auth.user_id)
            except InsufficientStockError as e:
                raise HTTPException(409, str(e))
            # 原子函数经 SQL 更新主档 stock，绕过 ORM 身份映射，刷新保持一致
            await db.refresh(p)
        else:
            p.stock = stock_new
    _validate_listing_ready(name=p.name, price_cents=p.price_cents,
                            category_id=p.category_id, active=p.active)
    if explicit_slug is not None:
        await _set_product_slug(db, p, explicit_slug)
    elif not (p.slug or "").strip():
        await _set_product_slug(db, p)
    await enqueue_event(db, tenant_id=tid, event_type="product.updated",
                        idempotency_key=f"product:{product_id}:updated:{_now().timestamp()}",
                        aggregate_type="product", aggregate_id=product_id,
                        payload={"product_id": product_id,
                                 "active": p.active})
    await db.commit()
    await invalidate_prefix(f"cat:list:{tid}|")
    await invalidate_prefix("cat:tree:")
    return {"ok": True}


class ProductBatchIn(BaseModel):
    action: Literal["activate", "deactivate", "delete", "set_category", "set_price"]
    ids: list[str] = Field(min_length=1, max_length=200)
    category_id: str | None = None          # set_category 用
    price_cents: int | None = Field(default=None, ge=0)   # set_price 用
    currency: str | None = None


@router.post("/products/batch")
async def batch_products(body: ProductBatchIn,
                          auth: AuthContext = Depends(_erp_operator),
                          db=Depends(get_db_erp)):
    """批量操作：上架 / 下架 / 删除 / 改分类 / 改价。事务内逐条校验归属。"""
    tid = auth.tenant_id
    rows = (await db.scalars(select(Product).where(
        Product.tenant_id == tid, Product.id.in_(body.ids)))).all()
    found = {p.id for p in rows}
    missing = [i for i in body.ids if i not in found]
    if missing:
        raise HTTPException(400, f"以下商品不存在或无权限: {missing[:5]}")
    updated = 0
    failed: list[dict] = []
    for p in rows:
        try:
            if body.action == "activate":
                _validate_listing_ready(name=p.name, price_cents=p.price_cents,
                                        category_id=p.category_id, active=True)
                p.active = True
            elif body.action == "deactivate":
                p.active = False
            elif body.action == "delete":
                # 先清依赖（弱引用/外键），再删主档，避免外键冲突
                await db.execute(delete(ProductVariant).where(
                    ProductVariant.tenant_id == tid, ProductVariant.product_id == p.id))
                await db.execute(delete(ErpProductImage).where(
                    ErpProductImage.tenant_id == tid, ErpProductImage.product_id == p.id))
                await db.execute(delete(ErpProductExtra).where(
                    ErpProductExtra.tenant_id == tid, ErpProductExtra.product_id == p.id))
                await db.delete(p)
                updated += 1
                continue
            elif body.action == "set_category":
                if not body.category_id:
                    raise HTTPException(400, "set_category 需要 category_id")
                p.category_id = body.category_id
            elif body.action == "set_price":
                if body.price_cents is None:
                    raise HTTPException(400, "set_price 需要 price_cents")
                await enqueue_price_changed(
                    db, tenant_id=auth.tenant_id, product_id=p.id,
                    old_cents=p.price_cents, new_cents=body.price_cents,
                    currency=body.currency or p.currency, source="batch")
                p.price_cents = body.price_cents
                if body.currency:
                    p.currency = body.currency
        except HTTPException as exc:
            failed.append({"id": p.id, "name": p.name, "error": exc.detail})
            continue
        p.updated_at = _now()
        updated += 1
    await enqueue_event(db, tenant_id=tid, event_type="product.batch",
                        idempotency_key=f"product-batch:{tid}:{_now().timestamp()}",
                        aggregate_type="product",
                        payload={"action": body.action, "ids": body.ids,
                                 "updated": updated})
    await db.commit()
    await invalidate_prefix(f"cat:list:{tid}|")
    await invalidate_prefix("cat:tree:")
    return {"ok": True, "updated": updated, "action": body.action,
            "failed": failed}


def _csv_int(v, default: int = 0) -> int:
    try:
        return int(float(str(v).strip())) if v not in (None, "") else default
    except (ValueError, TypeError):
        return default


_PRODUCT_CSV_COLUMNS = [
    "id", "name", "category_id", "price_cents", "currency", "stock",
    "reserved_stock", "safety_stock", "weight_g", "active", "barcode",
    "purchase_price_cents", "supplier_name", "source_channel",
    "sales_30d", "in_transit", "listing_status",
]


@router.get("/products/export")
async def export_products(keyword: str | None = Query(None),
                          category_id: str | None = Query(None),
                          supplier_id: str | None = Query(None),
                          active: bool | None = Query(None),
                          low_stock_only: bool = Query(False),
                          auth: AuthContext = Depends(get_auth),
                          db=Depends(get_db_erp)):
    """导出商品 CSV（text/csv）。沿用列表筛选条件。"""
    tid = auth.tenant_id
    q = select(Product).where(Product.tenant_id == tid)
    if keyword:
        q = q.where(Product.name.ilike(f"%{keyword}%"))
    if category_id:
        q = q.where(Product.category_id == category_id)
    if supplier_id:
        sub = select(ErpProductExtra.product_id).where(
            ErpProductExtra.tenant_id == tid,
            ErpProductExtra.supplier_id == supplier_id)
        q = q.where(Product.id.in_(sub))
    if active is not None:
        q = q.where(Product.active == active)
    if low_stock_only:
        q = q.where(Product.stock <= Product.safety_stock)
    rows = (await db.scalars(q.order_by(Product.created_at.desc()))).all()
    extras = {e.product_id: e for e in (await db.scalars(select(ErpProductExtra).where(
        ErpProductExtra.tenant_id == tid,
        ErpProductExtra.product_id.in_([p.id for p in rows])))).all()}
    suppliers = {s.id: s.name for s in (await db.scalars(select(ErpSupplier).where(
        ErpSupplier.tenant_id == tid))).all()}
    metrics = await _product_metrics(db, tid, [p.id for p in rows])
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(_PRODUCT_CSV_COLUMNS)
    for p in rows:
        e = extras.get(p.id)
        m = metrics.get(p.id, {})
        w.writerow([
            p.id, p.name, p.category_id, p.price_cents, p.currency, p.stock,
            p.reserved_stock, p.safety_stock, p.weight_g, int(p.active),
            e.barcode if e else "", e.purchase_price_cents if e else 0,
            suppliers.get(e.supplier_id, "") if e else "",
            e.source_channel if e else "self",
            m.get("sales_30d", 0), m.get("in_transit", 0),
            m.get("listing_status", "not_listed"),
        ])
    headers = {"Content-Disposition": "attachment; filename=products_export.csv"}
    return Response(content=buf.getvalue(), media_type="text/csv", headers=headers)


@router.post("/products/import")
async def import_products(file: UploadFile,
                          auth: AuthContext = Depends(_erp_operator),
                          db=Depends(get_db_erp)):
    """从 CSV 导入商品：按 id 匹配则更新，否则新建。stock 由原子库存系统维护，不在此直写。"""
    tid = auth.tenant_id
    data = (await file.read()).decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(data))
    created = updated = skipped = 0
    supplier_cache: dict[str, str] = {}
    for r in reader:
        name = (r.get("name") or "").strip()
        if not name:
            skipped += 1
            continue
        pid = (r.get("id") or "").strip()
        price = _csv_int(r.get("price_cents"))
        currency = (r.get("currency") or "USD").strip() or "USD"
        cat = (r.get("category_id") or "").strip()
        safety = _csv_int(r.get("safety_stock"), 5)
        weight = _csv_int(r.get("weight_g"), 0)
        barcode = (r.get("barcode") or "").strip()
        pp = _csv_int(r.get("purchase_price_cents"), 0)
        sname = (r.get("supplier_name") or "").strip()
        active = (r.get("active") or "").strip().lower() not in ("0", "false", "no")
        if active and (price <= 0 or not cat):
            skipped += 1
            continue
        existing = None
        if pid:
            existing = (await db.scalars(select(Product).where(
                Product.tenant_id == tid, Product.id == pid))).first()
        sid = ""
        if sname:
            sid = supplier_cache.get(sname)
            if sid is None:
                s = (await db.scalars(select(ErpSupplier).where(
                    ErpSupplier.tenant_id == tid, ErpSupplier.name == sname))).first()
                sid = s.id if s else ""
                supplier_cache[sname] = sid
        if existing:
            existing.name = name
            await enqueue_price_changed(
                db, tenant_id=auth.tenant_id, product_id=existing.id,
                old_cents=existing.price_cents, new_cents=price,
                currency=currency, source="import")
            existing.price_cents = price
            existing.currency = currency
            existing.category_id = cat
            existing.safety_stock = safety
            existing.weight_g = weight
            existing.active = active
            existing.updated_at = _now()
            e = await _ensure_extra(db, tid, existing.id)
            updated += 1
        else:
            p = Product(tenant_id=tid, name=name, price_cents=price,
                        currency=currency, category_id=cat, safety_stock=safety,
                        weight_g=weight, active=active)
            await _set_product_slug(db, p)
            db.add(p)
            await db.flush()
            e = await _ensure_extra(db, tid, p.id)
            created += 1
        e.barcode = barcode
        e.purchase_price_cents = pp
        e.supplier_id = sid
    await enqueue_event(db, tenant_id=tid, event_type="product.imported",
                        idempotency_key=f"product-import:{tid}:{_now().timestamp()}",
                        aggregate_type="product",
                        payload={"created": created, "updated": updated,
                                 "skipped": skipped})
    await db.commit()
    await invalidate_prefix(f"cat:list:{tid}|")
    await invalidate_prefix("cat:tree:")
    return {"ok": True, "created": created, "updated": updated, "skipped": skipped}


@router.get("/products/{product_id}")
async def get_product(product_id: str, auth: AuthContext = Depends(get_auth),
                      db=Depends(get_db_erp)):
    tid = auth.tenant_id
    p = await _product_or_404(db, tid, product_id)
    e = await _extra(db, tid, product_id)
    variants = (await db.scalars(select(ProductVariant).where(
        ProductVariant.tenant_id == tid,
        ProductVariant.product_id == product_id))).all()
    images = (await db.scalars(select(ErpProductImage).where(
        ErpProductImage.tenant_id == tid,
        ErpProductImage.product_id == product_id)
        .order_by(ErpProductImage.is_primary.desc(),
                  ErpProductImage.sort_order))).all()
    listings = (await db.scalars(select(ErpChannelListing).where(
        ErpChannelListing.tenant_id == tid,
        ErpChannelListing.product_id == product_id)
        .order_by(ErpChannelListing.channel))).all()
    return {"product": {
        "id": p.id, "name": p.name, "description": p.description,
        "names": p.names, "descriptions": p.descriptions,
        "price_cents": p.price_cents,
         "currency": p.currency, "stock": p.stock,
         "reserved_stock": p.reserved_stock,
         "safety_stock": p.safety_stock, "weight_g": p.weight_g,
        "category_id": p.category_id, "active": p.active,
        "image_url": p.image_url, "compliance_required": p.compliance_required,
        "battery": p.battery, "certifications": p.certifications,
        "option_names": p.option_names,
        "barcode": e.barcode if e else "",
        "purchase_price_cents": e.purchase_price_cents if e else 0,
        "supplier_id": e.supplier_id if e else "",
        "tags": e.tags if e else [],
        "source_channel": e.source_channel if e else "self",
        "source_url": e.source_url if e else "",
    }, "variants": [{
        "id": v.id, "sku": v.sku, "options": v.options,
        "price_cents": v.price_cents, "stock": v.stock,
         "reserved_stock": v.reserved_stock,
         "safety_stock": v.safety_stock, "weight_g": v.weight_g,
        "image_url": v.image_url, "active": v.active} for v in variants],
         "images": [{
             "id": i.id, "url": i.url, "sort_order": i.sort_order,
             "is_primary": i.is_primary} for i in images],
         "channels": [{
             "channel": x.channel, "status": x.status,
             "external_id": x.external_id,
             "last_synced_at": (x.last_synced_at.isoformat()
                                 if x.last_synced_at else None),
             "last_error": x.last_error} for x in listings]}


class ProductExtraUpdate(BaseModel):
    barcode: str = ""
    purchase_price_cents: int = Field(default=0, ge=0)
    supplier_id: str = ""
    tags: list[str] = Field(default_factory=list)
    source_channel: str = "self"
    source_url: str = ""


@router.put("/products/{product_id}/extra")
async def update_product_extra(product_id: str, body: ProductExtraUpdate,
                               auth: AuthContext = Depends(_erp_operator),
                               db=Depends(get_db_erp)):
    tid = auth.tenant_id
    p = await db.scalar(select(Product).where(
        Product.tenant_id == tid, Product.id == product_id))
    if not p:
        raise HTTPException(404, "product not found")
    await _require_supplier(db, tid, body.supplier_id)
    e = await _ensure_extra(db, tid, product_id)
    e.barcode = body.barcode
    e.purchase_price_cents = body.purchase_price_cents
    e.supplier_id = body.supplier_id
    e.tags = body.tags
    e.source_channel = body.source_channel
    e.source_url = body.source_url
    await db.commit()
    return {"ok": True}


# ---------- SKU（规格）管理 ----------
class VariantCreate(BaseModel):
    sku: str = Field(min_length=1, max_length=128)
    options: dict = Field(default_factory=dict)   # {"Size": "M", "Color": "Black"}
    price_cents: int = Field(default=0, ge=0)        # 0 = 随主档
    stock: int = Field(default=0, ge=0)
    safety_stock: int = Field(default=5, ge=0)
    weight_g: int = Field(default=0, ge=0)           # 0 = 随主档
    image_url: str = ""


async def _product_or_404(db, tid: str, product_id: str) -> Product:
    p = await db.scalar(select(Product).where(
        Product.tenant_id == tid, Product.id == product_id))
    if not p:
        raise HTTPException(404, "product not found")
    return p


@router.post("/products/{product_id}/variants")
async def create_variant(product_id: str, body: VariantCreate,
                         auth: AuthContext = Depends(_erp_operator),
                         db=Depends(get_db_erp)):
    tid = auth.tenant_id
    await _product_or_404(db, tid, product_id)
    dup = await db.scalar(select(ProductVariant).where(
        ProductVariant.tenant_id == tid, ProductVariant.sku == body.sku))
    if dup:
        raise HTTPException(409, f"sku exists: {body.sku}")
    v = ProductVariant(tenant_id=tid, product_id=product_id, sku=body.sku,
                       options=body.options, price_cents=body.price_cents,
                       stock=body.stock, safety_stock=body.safety_stock,
                       weight_g=body.weight_g, image_url=body.image_url)
    db.add(v)
    await db.commit()
    return {"ok": True, "id": v.id}


@router.put("/products/{product_id}/variants/{variant_id}")
async def update_variant(product_id: str, variant_id: str,
                         body: VariantCreate,
                         auth: AuthContext = Depends(_erp_operator),
                         db=Depends(get_db_erp)):
    tid = auth.tenant_id
    await _product_or_404(db, tid, product_id)
    v = await db.scalar(select(ProductVariant).where(
        ProductVariant.tenant_id == tid, ProductVariant.id == variant_id,
        ProductVariant.product_id == product_id))
    if not v:
        raise HTTPException(404, "variant not found")
    dup = await db.scalar(select(ProductVariant).where(
        ProductVariant.tenant_id == tid, ProductVariant.sku == body.sku,
        ProductVariant.id != variant_id))
    if dup:
        raise HTTPException(409, f"sku exists: {body.sku}")
    v.sku = body.sku
    v.options = body.options
    await enqueue_price_changed(
        db, tenant_id=auth.tenant_id, product_id=v.product_id,
        variant_id=v.id, old_cents=v.price_cents,
        new_cents=body.price_cents, source="variant_update")
    v.price_cents = body.price_cents
    v.stock = body.stock
    v.safety_stock = body.safety_stock
    v.weight_g = body.weight_g
    v.image_url = body.image_url
    v.updated_at = _now()
    await db.commit()
    return {"ok": True}


@router.delete("/products/{product_id}/variants/{variant_id}")
async def delete_variant(product_id: str, variant_id: str,
                         auth: AuthContext = Depends(_erp_operator),
                         db=Depends(get_db_erp)):
    tid = auth.tenant_id
    await _product_or_404(db, tid, product_id)
    v = await db.scalar(select(ProductVariant).where(
        ProductVariant.tenant_id == tid, ProductVariant.id == variant_id,
        ProductVariant.product_id == product_id))
    if not v:
        raise HTTPException(404, "variant not found")
    await db.delete(v)
    await db.commit()
    return {"ok": True}


# ---------- 图片管理（MinIO + 商品图册） ----------
async def _put_image(file: UploadFile) -> tuple[str, str]:
    """校验并上传到 MinIO，返回 (key, url)。"""
    data = await file.read()
    if len(data) > _IMAGE_MAX:
        raise HTTPException(413, "image too large (max 2MB)")
    mime = (file.content_type or "").split(";")[0].strip().lower()
    ext = _IMAGE_MIME.get(mime)
    if not ext:
        raise HTTPException(415, "only png/jpeg/webp/gif images are supported")
    key = f"products/erp/{_uuid.uuid4().hex}{ext}"
    try:
        await object_storage.put(key, data, mime)
    except Exception as e:  # noqa: BLE001
        log.warning("upload to object storage failed: %s", e)
        raise HTTPException(503, "storage unavailable")
    return key, f"/v1/erp/images/{key}"


@router.post("/products/{product_id}/images")
async def upload_product_image(product_id: str, file: UploadFile,
                                auth: AuthContext = Depends(_erp_operator),
                               db=Depends(get_db_erp)):
    """上传商品图并加入图册（首张自动设为主图并回填 product.image_url）。"""
    tid = auth.tenant_id
    p = await _product_or_404(db, tid, product_id)
    key, url = await _put_image(file)
    cnt = await db.scalar(select(func.count()).select_from(
        ErpProductImage).where(ErpProductImage.tenant_id == tid,
                               ErpProductImage.product_id == product_id))
    img = ErpProductImage(tenant_id=tid, product_id=product_id,
                          image_key=key, url=url,
                          sort_order=int(cnt or 0),
                          is_primary=(cnt == 0))
    db.add(img)
    if not p.image_url:
        p.image_url = url
    await db.commit()
    return {"ok": True, "id": img.id, "url": url, "is_primary": img.is_primary}


@router.get("/products/{product_id}/images")
async def list_product_images(product_id: str,
                              auth: AuthContext = Depends(get_auth),
                              db=Depends(get_db_erp)):
    """商品图册列表。"""
    tid = auth.tenant_id
    await _product_or_404(db, tid, product_id)
    rows = (await db.scalars(select(ErpProductImage).where(
        ErpProductImage.tenant_id == tid,
        ErpProductImage.product_id == product_id)
        .order_by(ErpProductImage.is_primary.desc(),
                  ErpProductImage.sort_order))).all()
    return {"images": [{
        "id": i.id, "url": i.url, "sort_order": i.sort_order,
        "is_primary": i.is_primary} for i in rows]}


@router.delete("/products/{product_id}/images/{image_id}")
async def delete_product_image(product_id: str, image_id: str,
                               auth: AuthContext = Depends(_erp_operator),
                               db=Depends(get_db_erp)):
    """删除图册图片（同步删 MinIO 对象；若为主图则顺延下一张）。"""
    tid = auth.tenant_id
    p = await _product_or_404(db, tid, product_id)
    img = await db.scalar(select(ErpProductImage).where(
        ErpProductImage.tenant_id == tid,
        ErpProductImage.product_id == product_id,
        ErpProductImage.id == image_id))
    if not img:
        raise HTTPException(404, "image not found")
    key, was_primary = img.image_key, img.is_primary
    await db.delete(img)
    if was_primary:
        next_img = await db.scalar(select(ErpProductImage).where(
            ErpProductImage.tenant_id == tid,
            ErpProductImage.product_id == product_id)
            .order_by(ErpProductImage.sort_order).limit(1))
        if next_img:
            next_img.is_primary = True
            p.image_url = next_img.url
        else:
            p.image_url = ""
    await db.commit()
    if key:
        try:
            await object_storage.delete(key)
        except Exception as e:  # noqa: BLE001
            log.warning("delete object %s failed: %s", key, e)
    return {"ok": True}


@router.post("/products/{product_id}/images/{image_id}/primary")
async def set_primary_image(product_id: str, image_id: str,
                            auth: AuthContext = Depends(_erp_operator),
                            db=Depends(get_db_erp)):
    """设为主图：更新图册标记并回填 product.image_url。"""
    tid = auth.tenant_id
    p = await _product_or_404(db, tid, product_id)
    img = await db.scalar(select(ErpProductImage).where(
        ErpProductImage.tenant_id == tid,
        ErpProductImage.product_id == product_id,
        ErpProductImage.id == image_id))
    if not img:
        raise HTTPException(404, "image not found")
    await db.execute(update(ErpProductImage)
                     .where(ErpProductImage.tenant_id == tid,
                            ErpProductImage.product_id == product_id)
                     .values(is_primary=False))
    img.is_primary = True
    p.image_url = img.url
    await db.commit()
    return {"ok": True}


class ReorderIn(BaseModel):
    image_ids: list[str]   # 按目标顺序排列


@router.post("/products/{product_id}/images/reorder")
async def reorder_product_images(product_id: str, body: ReorderIn,
                                 auth: AuthContext = Depends(_erp_operator),
                                 db=Depends(get_db_erp)):
    """图册排序：按 image_ids 顺序重写 sort_order。"""
    tid = auth.tenant_id
    await _product_or_404(db, tid, product_id)
    rows = (await db.scalars(select(ErpProductImage).where(
        ErpProductImage.tenant_id == tid,
        ErpProductImage.product_id == product_id))).all()
    by_id = {i.id: i for i in rows}
    for pos, iid in enumerate(body.image_ids):
        if iid in by_id:
            by_id[iid].sort_order = pos
    await db.commit()
    return {"ok": True}


@router.post("/variants/{variant_id}/image")
async def upload_variant_image(variant_id: str, file: UploadFile,
                               auth: AuthContext = Depends(_erp_operator),
                               db=Depends(get_db_erp)):
    """规格（SKU）图上传：更新 variant.image_url。"""
    tid = auth.tenant_id
    v = await db.scalar(select(ProductVariant).where(
        ProductVariant.tenant_id == tid, ProductVariant.id == variant_id))
    if not v:
        raise HTTPException(404, "variant not found")
    key, url = await _put_image(file)
    v.image_url = url
    v.updated_at = _now()
    await db.commit()
    return {"ok": True, "url": url}


@router.get("/images/{key:path}")
async def get_image(key: str):
    """图片读取端点：从 MinIO 回源（仅允许 products/ 前缀对象）。"""
    if not key.startswith("products/"):
        raise HTTPException(404, "not found")
    try:
        data = await object_storage.get(key)
    except Exception as e:  # noqa: BLE001
        log.warning("image fetch failed %s: %s", key, e)
        raise HTTPException(404, "image not found")
    mime = "image/png"
    if key.lower().endswith(".jpg"):
        mime = "image/jpeg"
    elif key.lower().endswith(".webp"):
        mime = "image/webp"
    elif key.lower().endswith(".gif"):
        mime = "image/gif"
    return Response(content=data, media_type=mime)


# ============================================================
# 2. 库存管理（多仓 + 流水 + 预警）
# ============================================================
class WarehouseCreate(BaseModel):
    name: str
    code: str
    region: str = ""
    is_default: bool = False


@router.get("/warehouses")
async def list_warehouses(auth: AuthContext = Depends(get_auth),
                          db=Depends(get_db_erp)):
    rows = (await db.scalars(select(ErpWarehouse).where(
        ErpWarehouse.tenant_id == auth.tenant_id)
        .order_by(ErpWarehouse.is_default.desc(),
                  ErpWarehouse.created_at))).all()
    return {"warehouses": [{
        "id": w.id, "name": w.name, "code": w.code, "region": w.region,
        "is_default": w.is_default, "active": w.active} for w in rows]}


@router.post("/warehouses")
async def create_warehouse(body: WarehouseCreate,
                           auth: AuthContext = Depends(_erp_operator),
                           db=Depends(get_db_erp)):
    tid = auth.tenant_id
    dup = await db.scalar(select(ErpWarehouse).where(
        ErpWarehouse.tenant_id == tid, ErpWarehouse.code == body.code))
    if dup:
        raise HTTPException(409, "warehouse code exists")
    if body.is_default:
        await db.execute(update(ErpWarehouse)
                         .where(ErpWarehouse.tenant_id == tid)
                         .values(is_default=False))
    db.add(ErpWarehouse(tenant_id=tid, name=body.name, code=body.code,
                        region=body.region, is_default=body.is_default))
    await db.commit()
    return {"ok": True}


class WarehouseUpdate(BaseModel):
    name: str | None = None
    region: str | None = None
    is_default: bool | None = None
    active: bool | None = None


@router.put("/warehouses/{warehouse_id}")
async def update_warehouse(warehouse_id: str, body: WarehouseUpdate,
                           auth: AuthContext = Depends(_erp_operator),
                           db=Depends(get_db_erp)):
    """编辑仓库（名称/区域/默认/启停）。"""
    tid = auth.tenant_id
    w = await db.scalar(select(ErpWarehouse).where(
        ErpWarehouse.tenant_id == tid, ErpWarehouse.id == warehouse_id))
    if not w:
        raise HTTPException(404, "warehouse not found")
    if body.is_default:
        await db.execute(update(ErpWarehouse)
                         .where(ErpWarehouse.tenant_id == tid)
                         .values(is_default=False))
    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(w, field, value)
    await db.commit()
    return {"ok": True}


@router.get("/inventory")
async def list_inventory(product_id: str | None = Query(None),
                         warehouse_id: str | None = Query(None),
                         low_stock_only: bool = Query(False),
                         keyword: str | None = Query(None),
                         page: int = Query(1, ge=1),
                         page_size: int = Query(20, ge=1, le=200),
                         auth: AuthContext = Depends(get_auth),
                         db=Depends(get_db_erp)):
    tid = auth.tenant_id
    q = select(ErpInventory).where(ErpInventory.tenant_id == tid)
    need_product = bool(keyword) or low_stock_only
    if need_product:
        q = q.join(Product, Product.id == ErpInventory.product_id)
    if product_id:
        q = q.where(ErpInventory.product_id == product_id)
    if warehouse_id:
        q = q.where(ErpInventory.warehouse_id == warehouse_id)
    if keyword:
        q = q.where(Product.name.ilike(f"%{keyword}%"))
    if low_stock_only:
        q = q.where((ErpInventory.qty - ErpInventory.locked_qty)
                    <= Product.safety_stock)
    total = await db.scalar(select(func.count()).select_from(q.subquery()))
    rows = (await db.scalars(q.order_by(ErpInventory.updated_at.desc())
                             .offset((page - 1) * page_size)
                             .limit(page_size))).all()
    warehouses = {w.id: w for w in
                  (await db.scalars(select(ErpWarehouse).where(
                      ErpWarehouse.tenant_id == tid))).all()}
    products = {p.id: p for p in
                (await db.scalars(select(Product).where(
                    Product.tenant_id == tid,
                    Product.id.in_([r.product_id for r in rows])))).all()}
    out = []
    for r in rows:
        p = products.get(r.product_id)
        out.append({
            "id": r.id, "product_id": r.product_id,
            "product_name": p.name if p else "",
            "variant_id": r.variant_id,
            "warehouse": warehouses.get(r.warehouse_id).name
            if r.warehouse_id in warehouses else "",
            "qty": r.qty, "locked_qty": r.locked_qty,
            "safety_stock": p.safety_stock if p else 0,
        })
    return {"total": total, "page": page, "page_size": page_size,
            "items": out}


class MovementIn(BaseModel):
    warehouse_id: str | None = None
    product_id: str
    variant_id: str = ""
    qty: int = Field(gt=0)
    type: Literal["in", "out", "adjust"] = "in"
    reason: str = ""


@router.post("/inventory/movement")
async def stock_movement(body: MovementIn,
                         auth: AuthContext = Depends(_erp_operator),
                         db=Depends(get_db_erp)):
    tid = auth.tenant_id
    wid = body.warehouse_id or await _default_warehouse(db, tid)
    await _require_active_warehouse(db, tid, wid)
    delta = body.qty if body.type in ("in",) else -body.qty
    try:
        await atomic_adjust_stock(db, tid, wid, body.product_id,
                                  body.variant_id, delta, body.type,
                                  body.reason, by=auth.user_id)
    except InsufficientStockError as e:
        raise HTTPException(409, str(e))
    record_audit(db, auth, action="inventory.movement",
                 entity_type="product", entity_id=body.product_id,
                 after={"warehouse_id": wid, "variant_id": body.variant_id,
                        "delta": delta, "type": body.type})
    await db.commit()
    return {"ok": True, "warehouse_id": wid}


class TransferIn(BaseModel):
    product_id: str
    variant_id: str = ""
    qty: int = Field(gt=0)
    from_warehouse_id: str
    to_warehouse_id: str
    reason: str = ""


@router.post("/inventory/transfer")
async def stock_transfer(body: TransferIn,
                         auth: AuthContext = Depends(_erp_operator),
                         db=Depends(get_db_erp)):
    tid = auth.tenant_id
    if body.from_warehouse_id == body.to_warehouse_id:
        raise HTTPException(400, "same warehouse")
    await _require_active_warehouse(db, tid, body.from_warehouse_id)
    await _require_active_warehouse(db, tid, body.to_warehouse_id)
    from MAPstore.backend.domain.erp_models import ErpInventory
    avail = await db.scalar(select(ErpInventory.qty - ErpInventory.locked_qty).where(
        ErpInventory.tenant_id == tid,
        ErpInventory.warehouse_id == body.from_warehouse_id,
        ErpInventory.product_id == body.product_id,
        ErpInventory.variant_id == body.variant_id))
    if avail is not None and avail < body.qty:
        raise HTTPException(
            409, f"insufficient available stock (only {avail} available, "
                 f"{body.qty} requested): {body.product_id}/{body.variant_id}")
    # 固定先扣源仓、后增目标仓：若先入库会抬高主档 stock，
    # 源仓首建时误读到被抬高后的数量，超卖被静默放行。
    # （并发交叉调拨的死锁由 PG 死锁检测回滚一方，可安全重试。）
    try:
        await atomic_adjust_stock(db, tid, body.from_warehouse_id,
                                  body.product_id, body.variant_id,
                                  -body.qty, "transfer", body.reason,
                                  by=auth.user_id,
                                  to_warehouse_id=body.to_warehouse_id)
        await atomic_adjust_stock(db, tid, body.to_warehouse_id,
                                  body.product_id, body.variant_id,
                                  body.qty, "transfer", body.reason,
                                  by=auth.user_id)
    except InsufficientStockError as e:
        raise HTTPException(409, str(e))
    record_audit(db, auth, action="inventory.transfer",
                 entity_type="product", entity_id=body.product_id,
                 after={"from_warehouse_id": body.from_warehouse_id,
                        "to_warehouse_id": body.to_warehouse_id,
                        "variant_id": body.variant_id, "qty": body.qty})
    await db.commit()
    return {"ok": True}


@router.get("/inventory/movements")
async def list_movements(product_id: str | None = Query(None),
                         page: int = Query(1, ge=1),
                         page_size: int = Query(50, ge=1, le=200),
                         auth: AuthContext = Depends(get_auth),
                         db=Depends(get_db_erp)):
    q = select(ErpStockMovement).where(
        ErpStockMovement.tenant_id == auth.tenant_id)
    if product_id:
        q = q.where(ErpStockMovement.product_id == product_id)
    total = await db.scalar(select(func.count()).select_from(q.subquery()))
    rows = (await db.scalars(q.order_by(ErpStockMovement.created_at.desc())
                             .offset((page - 1) * page_size)
                             .limit(page_size))).all()
    return {"total": total, "page": page, "page_size": page_size, "items": [{
        "id": m.id, "type": m.type, "qty": m.qty, "product_id": m.product_id,
        "variant_id": m.variant_id, "warehouse_id": m.warehouse_id,
        "to_warehouse_id": m.to_warehouse_id, "reason": m.reason,
        "ref_id": m.ref_id, "created_at": m.created_at.isoformat()}
        for m in rows]}


@router.get("/inventory/low-stock")
async def low_stock_alerts(auth: AuthContext = Depends(get_auth),
                           db=Depends(get_db_erp)):
    """库存预警：主档与规格库存低于安全库存的商品。"""
    tid = auth.tenant_id
    prods = (await db.scalars(select(Product).where(
        Product.tenant_id == tid, Product.active.is_(True),
        Product.stock <= Product.safety_stock))).all()
    variants = (await db.scalars(select(ProductVariant).where(
        ProductVariant.tenant_id == tid, ProductVariant.active.is_(True),
        ProductVariant.stock <= ProductVariant.safety_stock))).all()
    return {"products": [{"id": p.id, "name": p.name, "stock": p.stock,
                          "safety_stock": p.safety_stock} for p in prods],
            "variants": [{"id": v.id, "sku": v.sku, "stock": v.stock,
                          "safety_stock": v.safety_stock} for v in variants]}


# ============================================================
# 3. 供应商
# ============================================================
class SupplierCreate(BaseModel):
    name: str
    contact_person: str = ""
    phone: str = ""
    email: str = ""
    country: str = ""
    payment_terms: str = "Net30"
    rating: int = 0
    note: str = ""
    source_channel: str = "manual"
    external_id: str = ""


@router.get("/suppliers")
async def list_suppliers(keyword: str | None = Query(None),
                         page: int = Query(1, ge=1),
                         page_size: int = Query(20, ge=1, le=100),
                         auth: AuthContext = Depends(get_auth),
                         db=Depends(get_db_erp)):
    q = select(ErpSupplier).where(ErpSupplier.tenant_id == auth.tenant_id)
    if keyword:
        q = q.where(ErpSupplier.name.ilike(f"%{keyword}%"))
    total = await db.scalar(select(func.count()).select_from(q.subquery()))
    rows = (await db.scalars(q.order_by(ErpSupplier.created_at.desc())
                             .offset((page - 1) * page_size)
                             .limit(page_size))).all()
    return {"total": total, "page": page, "page_size": page_size, "suppliers": [{
        "id": s.id, "name": s.name, "contact_person": s.contact_person,
        "phone": s.phone, "email": s.email, "country": s.country,
        "source_channel": s.source_channel, "external_id": s.external_id,
        "payment_terms": s.payment_terms, "rating": s.rating,
        "active": s.active, "note": s.note} for s in rows]}


@router.post("/suppliers")
async def create_supplier(body: SupplierCreate,
                          auth: AuthContext = Depends(_erp_operator),
                          db=Depends(get_db_erp)):
    tid = auth.tenant_id
    dup = await db.scalar(select(ErpSupplier).where(
        ErpSupplier.tenant_id == tid, ErpSupplier.name == body.name))
    if dup:
        raise HTTPException(409, "supplier exists")
    data = body.model_dump()
    data["source_channel"] = data["source_channel"].strip().lower() or "manual"
    db.add(ErpSupplier(tenant_id=tid, **data))
    await db.commit()
    return {"ok": True}


class SupplierUpdate(BaseModel):
    name: str | None = None
    contact_person: str | None = None
    phone: str | None = None
    email: str | None = None
    country: str | None = None
    payment_terms: str | None = None
    rating: int | None = None
    note: str | None = None
    active: bool | None = None
    source_channel: str | None = None
    external_id: str | None = None


@router.put("/suppliers/{supplier_id}")
async def update_supplier(supplier_id: str, body: SupplierUpdate,
                          auth: AuthContext = Depends(_erp_operator),
                          db=Depends(get_db_erp)):
    """编辑供应商（含停用 active=false）。"""
    tid = auth.tenant_id
    s = await db.scalar(select(ErpSupplier).where(
        ErpSupplier.tenant_id == tid, ErpSupplier.id == supplier_id))
    if not s:
        raise HTTPException(404, "supplier not found")
    data = body.model_dump(exclude_unset=True)
    if "source_channel" in data and data["source_channel"] is not None:
        data["source_channel"] = data["source_channel"].strip().lower() or "manual"
    if "name" in data and data["name"]:
        dup = await db.scalar(select(ErpSupplier).where(
            ErpSupplier.tenant_id == tid, ErpSupplier.name == data["name"],
            ErpSupplier.id != supplier_id))
        if dup:
            raise HTTPException(409, "supplier exists")
    for field, value in data.items():
        setattr(s, field, value)
    s.updated_at = _now()
    await db.commit()
    return {"ok": True}


# ============================================================
# 4. 智能采购（Agent 补货建议，失败降级规则）
# ============================================================
@router.get("/purchase/suggestions")
async def purchase_suggestions(auth: AuthContext = Depends(get_auth),
                               db=Depends(get_db_erp)):
    """智能补货建议（再订货点 ROP 模型）。

    对每个在售商品/规格：
      - 销量速度 velocity = 近 30 日销量 / 30（日）
      - 再订货点 reorder_point = ceil(velocity × 提前期) + 安全库存
      - 补货上限 order_up_to   = reorder_point + ceil(velocity × 补货周期)
      - 在途 on_order = 未取消采购单的未收数量（按商品/规格汇总）
      - 建议量 suggest = 向上取整到 MOQ(order_up_to − 当前库存 − 在途)
    仅列出 need-attention（建议量>0 或当前库存≤再订货点）的 SKU。
    Agent 生成说明文案；不可用时降级为规则文案。
    """
    tid = auth.tenant_id
    since = _now() - timedelta(days=_PURCHASE_WINDOW_DAYS)
    # 近窗口销量（商品级 + 规格级）
    sold_rows = (await db.execute(
        select(OrderItem.product_id, OrderItem.variant_id,
               func.sum(OrderItem.qty))
        .join(Order, Order.id == OrderItem.order_id)
        .where(OrderItem.tenant_id == tid,
               Order.created_at >= since,
               Order.status.notin_(["cancelled", "pending_payment"]))
        .group_by(OrderItem.product_id, OrderItem.variant_id))).all()
    sold_p: dict[str, int] = {}
    sold_v: dict[tuple[str, str], int] = {}
    for pid, vid, q in sold_rows:
        q = int(q or 0)
        sold_p[pid] = sold_p.get(pid, 0) + q
        if vid:
            sold_v[(pid, vid)] = sold_v.get((pid, vid), 0) + q
    # 在途采购（未取消 PO 的未收数量）
    po_rows = (await db.execute(
        select(ErpPurchaseItem.product_id, ErpPurchaseItem.variant_id,
               func.coalesce(func.sum(ErpPurchaseItem.qty
                                       - ErpPurchaseItem.received_qty), 0))
        .join(ErpPurchaseOrder,
              ErpPurchaseOrder.id == ErpPurchaseItem.purchase_order_id)
        .where(ErpPurchaseItem.tenant_id == tid,
               ErpPurchaseOrder.status.in_(["draft", "issued", "partial"]))
        .group_by(ErpPurchaseItem.product_id,
                  ErpPurchaseItem.variant_id))).all()
    on_order_p: dict[str, int] = {}
    on_order_v: dict[tuple[str, str], int] = {}
    for pid, vid, q in po_rows:
        q = int(q or 0)
        on_order_p[pid] = on_order_p.get(pid, 0) + q
        if vid:
            on_order_v[(pid, vid)] = on_order_v.get((pid, vid), 0) + q

    prods = (await db.scalars(select(Product).where(
        Product.tenant_id == tid, Product.active.is_(True)))).all()
    pname = {p.id: p.name for p in prods}
    variants = (await db.scalars(select(ProductVariant).where(
        ProductVariant.tenant_id == tid,
        ProductVariant.active.is_(True)))).all()
    var_by_prod: dict[str, list[ProductVariant]] = {}
    for v in variants:
        var_by_prod.setdefault(v.product_id, []).append(v)

    def _evaluate(stock: int, safety: int, sold: int, on_order: int):
        vel = sold / _PURCHASE_WINDOW_DAYS
        reorder_point = math.ceil(vel * _PURCHASE_LEAD_TIME_DAYS) + safety
        order_up_to = reorder_point + math.ceil(
            vel * _PURCHASE_REVIEW_CYCLE_DAYS)
        suggest = _round_moq(order_up_to - stock - on_order)
        if stock <= safety:
            urgency = "urgent"
        elif stock <= reorder_point:
            urgency = "soon"
        else:
            urgency = "ok"
        return vel, reorder_point, on_order, suggest, urgency

    items: list[dict] = []
    for p in prods:
        sold = sold_p.get(p.id, 0)
        on_order = on_order_p.get(p.id, 0)
        vars_ = var_by_prod.get(p.id)
        if vars_:
            # 有规格：按规格级给出建议，避免与商品总库存重复计数
            for v in vars_:
                vsold = sold_v.get((p.id, v.id), 0)
                von = on_order_v.get((p.id, v.id), 0)
                vel, rp, voo, suggest, urgency = _evaluate(
                    v.stock, v.safety_stock, vsold, von)
                if suggest <= 0 and v.stock > rp:
                    continue
                items.append({
                    "product_id": p.id, "variant_id": v.id, "sku": v.sku,
                    "name": f"{p.name} / {v.sku}",
                    "stock": v.stock, "safety_stock": v.safety_stock,
                    "reserved_stock": v.reserved_stock,
                    "sold_30d": int(vsold), "velocity_daily": round(vel, 3),
                    "reorder_point": int(rp), "on_order": int(voo),
                    "suggest_qty": int(suggest), "urgency": urgency})
        else:
            vel, rp, ooo, suggest, urgency = _evaluate(
                p.stock, p.safety_stock, sold, on_order)
            if suggest <= 0 and p.stock > rp:
                continue
            items.append({
                "product_id": p.id, "variant_id": "", "sku": "",
                "name": p.name, "stock": p.stock,
                "reserved_stock": p.reserved_stock,
                "safety_stock": p.safety_stock, "sold_30d": int(sold),
                "velocity_daily": round(vel, 3), "reorder_point": int(rp),
                "on_order": int(ooo), "suggest_qty": int(suggest),
                "urgency": urgency})

    # 排序：紧急优先，其次建议量降序
    _urg_rank = {"urgent": 0, "soon": 1, "ok": 2}
    items.sort(key=lambda x: (_urg_rank[x["urgency"]], -x["suggest_qty"]))
    if not items:
        return {"suggestions": [], "agent_note": "库存充足,暂无补货建议",
                "window_days": _PURCHASE_WINDOW_DAYS}
    note = None
    if erp_ai.ai_enabled():
        lines = "\n".join(
            f"{i['name']}: stock={i['stock']}, sold30d={i['sold_30d']}, "
            f"reorder_point={i['reorder_point']}, on_order={i['on_order']}, "
            f"suggest={i['suggest_qty']}, urgency={i['urgency']}"
            for i in items[:10])
        note = await erp_ai.suggest_purchase(
            tid, db, lines, "Cross-border seller, reorder suggestion based on "
                   "reorder-point model. Prioritize urgent SKUs.")
    if not note:
        urgent = sum(1 for i in items if i["urgency"] == "urgent")
        note = (f"检测到 {len(items)} 个 SKU 需关注(其中 {urgent} 个紧急):"
                "按建议量补货,优先满足再订货点以下的紧急商品。")
    return {"suggestions": items, "agent_note": note,
            "window_days": _PURCHASE_WINDOW_DAYS}


@router.post("/purchase/plans/generate")
async def generate_replenishment_plans(auth: AuthContext = Depends(_erp_operator),
                                       db=Depends(get_db_erp)):
    """把实时补货建议固化为可审批计划，不直接创建采购单。"""
    data = await purchase_suggestions(auth, db)
    agent_run = ErpAgentRun(
        tenant_id=auth.tenant_id, agent_type="replenishment_planner",
        status="running", intent="Generate replenishment plans from demand and supplier offers",
        idempotency_key=f"replenishment-agent:{auth.tenant_id}:{_now().date().isoformat()}",
        requested_by=auth.user_id, input_json={"window_days": data["window_days"]},
        started_at=_now())
    db.add(agent_run)
    await db.flush()
    _action(db, auth, agent_run.id, "inventory.get_available",
            status="succeeded", input_json={},
            output_json={"suggestion_count": len(data["suggestions"])})
    _action(db, auth, agent_run.id, "replenishment.generate_plan",
            status="succeeded", input_json={"window_days": data["window_days"]},
            output_json={"suggestion_count": len(data["suggestions"])})
    created = 0
    for item in data["suggestions"]:
        plan = await db.scalar(select(ErpReplenishmentPlan).where(
            ErpReplenishmentPlan.tenant_id == auth.tenant_id,
            ErpReplenishmentPlan.product_id == item["product_id"],
            ErpReplenishmentPlan.variant_id == item.get("variant_id", ""),
            ErpReplenishmentPlan.status == "draft"))
        if plan is None:
            plan = ErpReplenishmentPlan(
                tenant_id=auth.tenant_id,
                product_id=item["product_id"],
                variant_id=item.get("variant_id", ""))
            db.add(plan)
            created += 1
        fields = pure.build_replenishment_plan_fields(item)
        plan.recommended_qty = fields["recommended_qty"]
        plan.available_stock = fields["available_stock"]
        plan.reserved_stock = fields["reserved_stock"]
        plan.on_order = fields["on_order"]
        plan.forecast_daily = fields["forecast_daily"]
        plan.reorder_point = fields["reorder_point"]
        plan.confidence = fields["confidence"]
        plan.reason = fields["reason"]
        offer, score, supplier_reason = await _best_supplier_offer(
            db, auth.tenant_id, item["product_id"], item.get("variant_id", ""))
        plan.supplier_offer_id = offer.id if offer else ""
        plan.supplier_score = score
        plan.supplier_reason = supplier_reason
        plan.source_json = item
    record_audit(db, auth, action="replenishment_plans.generated",
                 entity_type="replenishment_plan", after={"created": created})
    await enqueue_event(
        db, tenant_id=auth.tenant_id, event_type="replenishment.generated",
        idempotency_key=f"replenishment:{auth.tenant_id}:{_now().date().isoformat()}",
        aggregate_type="replenishment_plan", payload={"created": created})
    agent_run.status = "completed"
    agent_run.completed_at = _now()
    agent_run.output_json = {"created": created,
                             "suggestions": len(data["suggestions"]),
                             "agent_note": data.get("agent_note", "")}
    record_audit(db, auth, action="agent.replenishment.completed",
                 entity_type="agent_run", entity_id=agent_run.id,
                 after=agent_run.output_json)
    await db.commit()
    return {"ok": True, "created": created,
            "suggestions": len(data["suggestions"]),
            "run_id": agent_run.id}


@router.get("/purchase/plans")
async def list_replenishment_plans(status: str | None = Query(None),
                                    page: int = Query(1, ge=1),
                                    page_size: int = Query(50, ge=1, le=200),
                                    auth: AuthContext = Depends(get_auth),
                                    db=Depends(get_db_erp)):
    q = select(ErpReplenishmentPlan).where(
        ErpReplenishmentPlan.tenant_id == auth.tenant_id)
    if status:
        q = q.where(ErpReplenishmentPlan.status == status)
    total = await db.scalar(select(func.count()).select_from(q.subquery()))
    rows = (await db.scalars(q.order_by(ErpReplenishmentPlan.created_at.desc())
                             .offset((page - 1) * page_size)
                             .limit(page_size))).all()
    names = {p.id: p.name for p in (await db.scalars(select(Product).where(
        Product.tenant_id == auth.tenant_id,
        Product.id.in_([r.product_id for r in rows])))).all()}
    return {"total": total, "page": page, "page_size": page_size,
            "plans": [{
                "id": r.id, "product_id": r.product_id,
                "product_name": names.get(r.product_id, ""),
                "variant_id": r.variant_id, "status": r.status,
                "recommended_qty": r.recommended_qty,
                "available_stock": r.available_stock,
                "reserved_stock": r.reserved_stock,
                "on_order": r.on_order,
                "forecast_daily": r.forecast_daily,
                "reorder_point": r.reorder_point,
                "confidence": r.confidence, "reason": r.reason,
                "supplier_offer_id": r.supplier_offer_id,
                "supplier_score": r.supplier_score,
                "supplier_reason": r.supplier_reason,
                "purchase_order_id": r.purchase_order_id,
                "created_at": r.created_at.isoformat()} for r in rows]}


@router.post("/purchase/plans/{plan_id}/approve")
async def approve_replenishment_plan(plan_id: str,
                                     auth: AuthContext = Depends(_erp_operator),
                                     db=Depends(get_db_erp)):
    plan = await db.scalar(select(ErpReplenishmentPlan).where(
        ErpReplenishmentPlan.tenant_id == auth.tenant_id,
        ErpReplenishmentPlan.id == plan_id))
    if not plan:
        raise HTTPException(404, "replenishment plan not found")
    if plan.status != "draft":
        raise HTTPException(409, "only draft plans can be approved")
    plan.status = "approved"
    plan.approved_by = auth.user_id
    plan.approved_at = _now()
    record_audit(db, auth, action="replenishment_plan.approved",
                 entity_type="replenishment_plan", entity_id=plan.id,
                 after={"recommended_qty": plan.recommended_qty})
    await db.commit()
    return {"ok": True, "status": plan.status}


class ReplenishmentOrderIn(BaseModel):
    supplier_id: str = ""
    offer_id: str = ""
    qty: int | None = Field(default=None, gt=0)


@router.post("/purchase/plans/{plan_id}/order")
async def order_replenishment_plan(plan_id: str, body: ReplenishmentOrderIn,
                                   auth: AuthContext = Depends(_erp_operator),
                                   db=Depends(get_db_erp)):
    plan = await db.scalar(select(ErpReplenishmentPlan).where(
        ErpReplenishmentPlan.tenant_id == auth.tenant_id,
        ErpReplenishmentPlan.id == plan_id))
    if not plan:
        raise HTTPException(404, "replenishment plan not found")
    if plan.status not in ("draft", "approved"):
        raise HTTPException(409, "plan is not orderable")
    qty = body.qty or plan.recommended_qty
    if qty <= 0:
        raise HTTPException(400, "planned quantity is zero")
    await _require_supplier(db, auth.tenant_id, body.supplier_id)
    product = await db.scalar(select(Product).where(
        Product.tenant_id == auth.tenant_id,
        Product.id == plan.product_id))
    if not product:
        raise HTTPException(404, "product not found")
    offer_id = body.offer_id or plan.supplier_offer_id
    offer = None
    if offer_id:
        offer = await db.scalar(select(ErpSupplierOffer).where(
            ErpSupplierOffer.tenant_id == auth.tenant_id,
            ErpSupplierOffer.id == offer_id,
            ErpSupplierOffer.product_id == plan.product_id,
            ErpSupplierOffer.variant_id == plan.variant_id,
            ErpSupplierOffer.status == "active"))
        if not offer:
            raise HTTPException(404, "supplier offer not found")
    extra = await _extra(db, auth.tenant_id, plan.product_id)
    unit = offer.unit_cost_cents if offer else (
        extra.purchase_price_cents if extra else 0)
    supplier_id = body.supplier_id or (
        offer.supplier_id if offer and offer.supplier_id else
        offer.seller_id if offer else "")
    po = ErpPurchaseOrder(tenant_id=auth.tenant_id, po_no=_po_no(_now()),
                          supplier_id=supplier_id,
                          supplier_offer_id=offer.id if offer else "",
                          total_cents=unit * qty)
    db.add(po)
    await db.flush()
    db.add(ErpPurchaseItem(tenant_id=auth.tenant_id,
                           purchase_order_id=po.id,
                           product_id=plan.product_id,
                           variant_id=plan.variant_id, qty=qty,
                           unit_price_cents=unit))
    plan.status = "ordered"
    plan.purchase_order_id = po.id
    plan.supplier_offer_id = offer.id if offer else plan.supplier_offer_id
    record_audit(db, auth, action="replenishment_plan.ordered",
                 entity_type="replenishment_plan", entity_id=plan.id,
                 after={"purchase_order_id": po.id, "qty": qty})
    await enqueue_event(
        db, tenant_id=auth.tenant_id, event_type="replenishment.ordered",
        idempotency_key=f"replenishment-plan:{plan.id}:ordered",
        aggregate_type="replenishment_plan", aggregate_id=plan.id,
        payload={"purchase_order_id": po.id, "qty": qty})
    await db.commit()
    return {"ok": True, "plan_id": plan.id, "purchase_order_id": po.id,
            "po_no": po.po_no}


class PurchaseItemCreate(BaseModel):
    product_id: str
    variant_id: str = ""
    qty: int = Field(gt=0)
    unit_price_cents: int | None = Field(default=None, ge=0)


class PurchaseOrderCreate(BaseModel):
    supplier_id: str = ""
    supplier_offer_id: str = ""
    expected_at: datetime | None = None
    note: str = ""
    items: list[PurchaseItemCreate] = Field(default_factory=list)


class PurchaseReconcileIn(BaseModel):
    invoice_no: str = Field(min_length=1, max_length=128)
    invoice_amount_cents: int = Field(ge=0)
    currency: str = Field(default="USD", min_length=3, max_length=8)
    note: str = ""


class PurchaseReconcileApproveIn(BaseModel):
    accept_variance: bool = False


class PurchaseShipmentCreate(BaseModel):
    carrier: str = ""
    tracking_no: str = Field(min_length=1, max_length=128)
    note: str = ""


class PurchaseShipmentStatusIn(BaseModel):
    status: str


class PurchaseReturnItemIn(BaseModel):
    item_id: str
    qty: int = Field(gt=0)


class PurchaseReturnIn(BaseModel):
    reason: str = ""
    items: list[PurchaseReturnItemIn] = Field(min_length=1)


@router.get("/purchase/orders")
async def list_purchase_orders(status: str | None = Query(None),
                               page: int = Query(1, ge=1),
                               page_size: int = Query(20, ge=1, le=100),
                               auth: AuthContext = Depends(get_auth),
                               db=Depends(get_db_erp)):
    q = select(ErpPurchaseOrder).where(
        ErpPurchaseOrder.tenant_id == auth.tenant_id)
    if status:
        q = q.where(ErpPurchaseOrder.status == status)
    total = await db.scalar(select(func.count()).select_from(q.subquery()))
    rows = (await db.scalars(q.order_by(ErpPurchaseOrder.created_at.desc())
                             .offset((page - 1) * page_size)
                             .limit(page_size))).all()
    suppliers = {s.id: s.name for s in
                 (await db.scalars(select(ErpSupplier).where(
                     ErpSupplier.tenant_id == auth.tenant_id))).all()}
    return {"total": total, "page": page, "page_size": page_size, "orders": [{
        "id": o.id, "po_no": o.po_no, "supplier_name": suppliers.get(
            o.supplier_id, ""), "status": o.status,
        "supplier_status": o.supplier_status,
        "total_cents": o.total_cents,
        "issued_at": o.issued_at.isoformat() if o.issued_at else None,
        "expected_at": o.expected_at.isoformat() if o.expected_at else None,
        "created_at": o.created_at.isoformat()} for o in rows]}


@router.get("/purchase/orders/{po_id}")
async def purchase_order_detail(po_id: str,
                                auth: AuthContext = Depends(get_auth),
                                db=Depends(get_db_erp)):
    """采购单明细（含行项目 + 供应商 + 已收/未收）。"""
    tid = auth.tenant_id
    po = await db.scalar(select(ErpPurchaseOrder).where(
        ErpPurchaseOrder.tenant_id == tid, ErpPurchaseOrder.id == po_id))
    if not po:
        raise HTTPException(404, "purchase order not found")
    items = (await db.scalars(select(ErpPurchaseItem).where(
        ErpPurchaseItem.tenant_id == tid,
                  ErpPurchaseItem.purchase_order_id == po_id))).all()
    shipments = (await db.scalars(select(ErpPurchaseShipment).where(
        ErpPurchaseShipment.tenant_id == tid,
        ErpPurchaseShipment.purchase_order_id == po_id)
        .order_by(ErpPurchaseShipment.created_at))).all()
    returns = (await db.scalars(select(ErpPurchaseReturn).where(
        ErpPurchaseReturn.tenant_id == tid,
        ErpPurchaseReturn.purchase_order_id == po_id)
        .order_by(ErpPurchaseReturn.created_at))).all()
    inspections = (await db.scalars(select(ErpPurchaseInspection).where(
        ErpPurchaseInspection.tenant_id == tid,
        ErpPurchaseInspection.purchase_order_id == po_id)
        .order_by(ErpPurchaseInspection.created_at))).all()
    supplier = await db.scalar(select(ErpSupplier).where(
        ErpSupplier.tenant_id == tid,
        ErpSupplier.id == po.supplier_id)) if po.supplier_id else None
    names = {p.id: p.name for p in
             (await db.scalars(select(Product).where(
                 Product.tenant_id == tid,
                 Product.id.in_([i.product_id for i in items])))).all()}
    return {"order": {
        "id": po.id, "po_no": po.po_no, "supplier_id": po.supplier_id,
        "supplier_name": supplier.name if supplier else "",
        "status": po.status, "total_cents": po.total_cents,
        "supplier_status": po.supplier_status,
        "supplier_offer_id": po.supplier_offer_id,
        "issued_at": po.issued_at.isoformat() if po.issued_at else None,
        "confirmed_at": po.confirmed_at.isoformat() if po.confirmed_at else None,
        "received_at": po.received_at.isoformat() if po.received_at else None,
        "note": po.note,
        "expected_at": po.expected_at.isoformat() if po.expected_at else None,
        "created_at": po.created_at.isoformat(),
        "items": [{
            "id": i.id, "product_id": i.product_id, "product_name": names.get(
                i.product_id, ""), "variant_id": i.variant_id,
             "qty": i.qty, "unit_price_cents": i.unit_price_cents,
             "received_qty": i.received_qty,
             "accepted_qty": i.accepted_qty,
             "rejected_qty": i.rejected_qty,
             "returned_qty": i.returned_qty}
         for i in items],
         "shipments": [{
             "id": s.id, "carrier": s.carrier, "tracking_no": s.tracking_no,
             "status": s.status,
             "tracking_status": s.tracking_status,
             "tracking_events": s.tracking_events,
             "shipped_at": s.shipped_at.isoformat(),
             "delivered_at": s.delivered_at.isoformat()
             if s.delivered_at else None,
             "last_polled_at": s.last_polled_at.isoformat()
             if s.last_polled_at else None,
             "last_error": s.last_error,
             "note": s.note,
         } for s in shipments],
         "returns": [{
             "id": r.id, "return_no": r.return_no, "status": r.status,
             "reason": r.reason, "items": r.items_json,
             "total_cents": r.total_cents,
             "created_at": r.created_at.isoformat(),
         } for r in returns],
         "inspections": [{
             "id": inspection.id, "purchase_item_id": inspection.purchase_item_id,
             "status": inspection.status,
             "received_qty": inspection.received_qty,
             "accepted_qty": inspection.accepted_qty,
             "rejected_qty": inspection.rejected_qty,
             "lot_no": inspection.lot_no,
             "serial_numbers": inspection.serial_numbers,
             "note": inspection.note,
             "inspected_at": inspection.inspected_at.isoformat(),
         } for inspection in inspections]}}


@router.post("/purchase/orders/{po_id}/shipments")
async def create_purchase_shipment(
        po_id: str, body: PurchaseShipmentCreate,
        auth: AuthContext = Depends(_erp_operator), db=Depends(get_db_erp)):
    po = await db.scalar(select(ErpPurchaseOrder).where(
        ErpPurchaseOrder.tenant_id == auth.tenant_id,
        ErpPurchaseOrder.id == po_id))
    if not po:
        raise HTTPException(404, "purchase order not found")
    if po.status in ("draft", "cancelled", "received"):
        raise HTTPException(409, "purchase order cannot be shipped")
    duplicate = await db.scalar(select(ErpPurchaseShipment).where(
        ErpPurchaseShipment.tenant_id == auth.tenant_id,
        ErpPurchaseShipment.tracking_no == body.tracking_no))
    if duplicate:
        raise HTTPException(409, "tracking number already exists")
    shipment = ErpPurchaseShipment(
        tenant_id=auth.tenant_id, purchase_order_id=po.id,
        carrier=body.carrier, tracking_no=body.tracking_no, note=body.note)
    db.add(shipment)
    po.supplier_status = "shipped"
    await db.flush()
    record_audit(db, auth, action="purchase_shipment.created",
                 entity_type="purchase_shipment", entity_id=shipment.id,
                 after={"po_id": po.id, "tracking_no": shipment.tracking_no})
    await enqueue_event(
        db, tenant_id=auth.tenant_id,
        event_type="purchase.shipment.in_transit",
        idempotency_key=f"purchase-shipment:{shipment.id}:in_transit",
        aggregate_type="purchase_shipment", aggregate_id=shipment.id,
        payload={"po_id": po.id, "shipment_id": shipment.id,
                 "tracking_no": shipment.tracking_no,
                 "carrier": shipment.carrier})
    await db.commit()
    return {"id": shipment.id, "status": shipment.status,
            "tracking_no": shipment.tracking_no}


@router.post("/purchase/shipments/{shipment_id}/status")
async def update_purchase_shipment_status(
        shipment_id: str, body: PurchaseShipmentStatusIn,
        auth: AuthContext = Depends(_erp_operator), db=Depends(get_db_erp)):
    shipment = await db.scalar(select(ErpPurchaseShipment).where(
        ErpPurchaseShipment.tenant_id == auth.tenant_id,
        ErpPurchaseShipment.id == shipment_id))
    if not shipment:
        raise HTTPException(404, "shipment not found")
    if body.status not in ("delivered", "cancelled"):
        raise HTTPException(422, "unsupported shipment status")
    if shipment.status != "in_transit":
        raise HTTPException(409, "shipment status cannot move backwards")
    po = await db.scalar(select(ErpPurchaseOrder).where(
        ErpPurchaseOrder.tenant_id == auth.tenant_id,
        ErpPurchaseOrder.id == shipment.purchase_order_id))
    shipment.status = body.status
    if body.status == "delivered":
        shipment.delivered_at = _now()
        if po and po.supplier_status == "shipped":
            po.supplier_status = "delivered"
    record_audit(db, auth, action="purchase_shipment.status_updated",
                 entity_type="purchase_shipment", entity_id=shipment.id,
                 after={"status": shipment.status})
    await enqueue_event(
        db, tenant_id=auth.tenant_id,
        event_type=f"purchase.shipment.{shipment.status}",
        idempotency_key=f"purchase-shipment:{shipment.id}:{shipment.status}",
        aggregate_type="purchase_shipment", aggregate_id=shipment.id,
        payload={"po_id": shipment.purchase_order_id,
                 "shipment_id": shipment.id,
                 "tracking_no": shipment.tracking_no,
                 "status": shipment.status})
    await db.commit()
    return {"id": shipment.id, "status": shipment.status}


@router.post("/purchase/shipments/{shipment_id}/poll")
async def poll_purchase_shipment_now(
        shipment_id: str, auth: AuthContext = Depends(_erp_operator),
        db=Depends(get_db_erp)):
    shipment = await db.scalar(select(ErpPurchaseShipment).where(
        ErpPurchaseShipment.tenant_id == auth.tenant_id,
        ErpPurchaseShipment.id == shipment_id))
    if not shipment:
        raise HTTPException(404, "shipment not found")
    from MAPstore.services.shop_erp.purchase_tracking import poll_purchase_shipment
    return await poll_purchase_shipment(db, shipment_id)


def _verify_supplier_webhook(raw: bytes, signature: str) -> bool:
    secret = settings.ERP_SUPPLIER_WEBHOOK_SECRET or ""
    if not secret or not signature:
        return False
    try:
        parts = dict(item.split("=", 1) for item in signature.split(","))
        timestamp = int(parts["t"])
        provided = parts["v1"]
    except (KeyError, ValueError):
        return False
    if abs(int(time.time()) - timestamp) > 300:
        return False
    expected = hmac.new(
        secret.encode(), f"{timestamp}.".encode() + raw,
        hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, provided)


@router.post("/webhooks/suppliers/{supplier_id}")
async def receive_supplier_webhook(
        supplier_id: str, request: Request,
        x_supplier_signature: str = Header(default=""), db=Depends(get_db_erp)):
    raw = await request.body()
    if not _verify_supplier_webhook(raw, x_supplier_signature):
        raise HTTPException(401, "invalid supplier webhook signature")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(400, "invalid webhook payload") from exc
    tenant_id = str(payload.get("tenant_id") or "")
    event_id = str(payload.get("event_id") or "")
    shipment_id = str(payload.get("shipment_id") or "")
    status = str(payload.get("status") or "")
    if not tenant_id or not event_id or not shipment_id:
        raise HTTPException(422, "tenant_id, event_id and shipment_id are required")
    if status not in ("in_transit", "delivered", "cancelled"):
        raise HTTPException(422, "unsupported shipment status")
    supplier = await db.scalar(select(ErpSupplier).where(
        ErpSupplier.tenant_id == tenant_id, ErpSupplier.id == supplier_id))
    if not supplier:
        raise HTTPException(404, "supplier not found")
    existing = await db.scalar(select(ErpSupplierWebhookEvent).where(
        ErpSupplierWebhookEvent.tenant_id == tenant_id,
        ErpSupplierWebhookEvent.supplier_id == supplier_id,
        ErpSupplierWebhookEvent.event_id == event_id))
    if existing:
        return {"ok": True, "status": existing.status, "duplicate": True}
    shipment = await db.scalar(select(ErpPurchaseShipment).where(
        ErpPurchaseShipment.tenant_id == tenant_id,
        ErpPurchaseShipment.id == shipment_id))
    po = await db.scalar(select(ErpPurchaseOrder).where(
        ErpPurchaseOrder.tenant_id == tenant_id,
        ErpPurchaseOrder.id == shipment.purchase_order_id,
        ErpPurchaseOrder.supplier_id == supplier_id)) if shipment else None
    if not shipment or not po:
        raise HTTPException(404, "shipment not found")
    if shipment.status != "in_transit":
        raise HTTPException(409, "shipment status cannot move backwards")
    event = ErpSupplierWebhookEvent(
        tenant_id=tenant_id, supplier_id=supplier_id, event_id=event_id,
        event_type="shipment.status", payload_json=payload, status="received")
    db.add(event)
    shipment.status = status
    if status == "delivered":
        shipment.delivered_at = _now()
        po.supplier_status = "delivered"
    elif status == "cancelled":
        po.supplier_status = "cancelled"
    event.status = "processed"
    event.processed_at = _now()
    await enqueue_event(
        db, tenant_id=tenant_id,
        event_type=f"purchase.shipment.{status}",
        idempotency_key=f"purchase-shipment:{shipment.id}:{status}",
        aggregate_type="purchase_shipment", aggregate_id=shipment.id,
        payload={"po_id": po.id, "shipment_id": shipment.id,
                 "tracking_no": shipment.tracking_no, "status": status,
                 "source": "supplier_webhook", "event_id": event_id})
    await db.commit()
    return {"ok": True, "status": event.status, "shipment_status": status}


@router.post("/purchase/orders/{po_id}/reconcile")
async def reconcile_purchase_invoice(po_id: str, body: PurchaseReconcileIn,
                                     auth: AuthContext = Depends(_erp_operator),
                                     db=Depends(get_db_erp)):
    po = await db.scalar(select(ErpPurchaseOrder).where(
        ErpPurchaseOrder.tenant_id == auth.tenant_id,
        ErpPurchaseOrder.id == po_id))
    if not po:
        raise HTTPException(404, "purchase order not found")
    existing = await db.scalar(select(ErpPurchaseReconciliation).where(
        ErpPurchaseReconciliation.tenant_id == auth.tenant_id,
        ErpPurchaseReconciliation.invoice_no == body.invoice_no))
    if existing:
        raise HTTPException(409, "invoice already reconciled")
    supplier = await db.scalar(select(ErpSupplier).where(
        ErpSupplier.tenant_id == auth.tenant_id,
        ErpSupplier.id == po.supplier_id)) if po.supplier_id else None
    variance = body.invoice_amount_cents - po.total_cents
    status = "matched" if variance == 0 else "variance"
    row = ErpPurchaseReconciliation(
        tenant_id=auth.tenant_id, purchase_order_id=po.id,
        invoice_no=body.invoice_no, currency=body.currency.upper(),
        order_amount_cents=po.total_cents,
        invoice_amount_cents=body.invoice_amount_cents,
        variance_cents=variance, status=status, note=body.note,
        due_at=_payment_due_at(supplier.payment_terms) if supplier else None,
        matched_at=_now() if status == "matched" else None)
    db.add(row)
    await db.flush()
    record_audit(db, auth, action="purchase_invoice.reconciled",
                 entity_type="purchase_order", entity_id=po.id,
                 after={"invoice_no": row.invoice_no, "status": status,
                        "variance_cents": variance})
    await enqueue_event(
        db, tenant_id=auth.tenant_id,
        event_type="purchase.invoice.reconciled",
        idempotency_key=f"purchase-invoice:{row.id}:reconciled",
        aggregate_type="purchase_order", aggregate_id=po.id,
        payload={"reconciliation_id": row.id, "po_id": po.id,
                 "invoice_no": row.invoice_no, "status": status,
                 "variance_cents": variance})
    await db.commit()
    return {"id": row.id, "status": row.status,
            "variance_cents": row.variance_cents,
            "order_amount_cents": row.order_amount_cents,
            "invoice_amount_cents": row.invoice_amount_cents,
            "due_at": row.due_at.isoformat() if row.due_at else None}


@router.get("/purchase/reconciliations")
async def list_purchase_reconciliations(status: str | None = Query(None),
                                        auth: AuthContext = Depends(get_auth),
                                        db=Depends(get_db_erp)):
    q = select(ErpPurchaseReconciliation).where(
        ErpPurchaseReconciliation.tenant_id == auth.tenant_id)
    if status:
        q = q.where(ErpPurchaseReconciliation.status == status)
    rows = (await db.scalars(q.order_by(
        ErpPurchaseReconciliation.created_at.desc()))).all()
    po_statuses = {po.id: po.status for po in
                   (await db.scalars(select(ErpPurchaseOrder).where(
                       ErpPurchaseOrder.tenant_id == auth.tenant_id,
                       ErpPurchaseOrder.id.in_({row.purchase_order_id
                                                for row in rows})))).all()}
    return {"reconciliations": [{
        "id": row.id, "purchase_order_id": row.purchase_order_id,
        "purchase_order_status": po_statuses.get(row.purchase_order_id, ""),
        "invoice_no": row.invoice_no, "currency": row.currency,
        "order_amount_cents": row.order_amount_cents,
        "invoice_amount_cents": row.invoice_amount_cents,
        "variance_cents": row.variance_cents, "status": row.status,
        "note": row.note,
        "due_at": row.due_at.isoformat() if row.due_at else None,
        "matched_at": row.matched_at.isoformat()
        if row.matched_at else None,
        "created_at": row.created_at.isoformat(),
    } for row in rows]}


@router.post("/purchase/reconciliations/{reconciliation_id}/approve")
async def approve_purchase_reconciliation(
        reconciliation_id: str, body: PurchaseReconcileApproveIn | None = None,
        auth: AuthContext = Depends(_erp_admin), db=Depends(get_db_erp)):
    row = await db.scalar(select(ErpPurchaseReconciliation).where(
        ErpPurchaseReconciliation.tenant_id == auth.tenant_id,
        ErpPurchaseReconciliation.id == reconciliation_id))
    if not row:
        raise HTTPException(404, "reconciliation not found")
    if row.status not in ("matched", "variance"):
        raise HTTPException(409, "reconciliation is not approvable")
    if row.status == "variance" and not (body and body.accept_variance):
        raise HTTPException(409, "variance must be explicitly accepted")
    po = await db.scalar(select(ErpPurchaseOrder).where(
        ErpPurchaseOrder.tenant_id == auth.tenant_id,
        ErpPurchaseOrder.id == row.purchase_order_id))
    if not po or po.status != "received":
        raise HTTPException(409, "purchase order must be fully received first")
    row.status = "approved"
    row.approved_by = auth.user_id
    row.approved_at = _now()
    record_audit(db, auth, action="purchase_invoice.approved",
                 entity_type="purchase_reconciliation", entity_id=row.id,
                 after={"status": row.status,
                        "accept_variance": bool(body and body.accept_variance)})
    await enqueue_event(
        db, tenant_id=auth.tenant_id, event_type="purchase.invoice.approved",
        idempotency_key=f"purchase-invoice:{row.id}:approved",
        aggregate_type="purchase_reconciliation", aggregate_id=row.id,
        payload={"reconciliation_id": row.id,
                 "purchase_order_id": row.purchase_order_id,
                 "variance_cents": row.variance_cents})
    await db.commit()
    return {"id": row.id, "status": row.status}


@router.post("/purchase/reconciliations/{reconciliation_id}/pay")
async def pay_purchase_reconciliation(
        reconciliation_id: str, auth: AuthContext = Depends(_erp_admin),
        db=Depends(get_db_erp)):
    row = await db.scalar(select(ErpPurchaseReconciliation).where(
        ErpPurchaseReconciliation.tenant_id == auth.tenant_id,
        ErpPurchaseReconciliation.id == reconciliation_id))
    if not row:
        raise HTTPException(404, "reconciliation not found")
    if row.status != "approved":
        raise HTTPException(409, "reconciliation must be approved before payment")
    row.status = "paid"
    row.paid_by = auth.user_id
    row.paid_at = _now()
    record_audit(db, auth, action="purchase_invoice.paid",
                 entity_type="purchase_reconciliation", entity_id=row.id,
                 after={"status": row.status})
    await enqueue_event(
        db, tenant_id=auth.tenant_id, event_type="purchase.invoice.paid",
        idempotency_key=f"purchase-invoice:{row.id}:paid",
        aggregate_type="purchase_reconciliation", aggregate_id=row.id,
        payload={"reconciliation_id": row.id,
                 "purchase_order_id": row.purchase_order_id,
                 "amount_cents": row.invoice_amount_cents,
                 "currency": row.currency})
    await db.commit()
    return {"id": row.id, "status": row.status}


@router.post("/purchase/orders")
async def create_purchase_order(body: PurchaseOrderCreate,
                                auth: AuthContext = Depends(_erp_operator),
                                db=Depends(get_db_erp)):
    tid = auth.tenant_id
    if not body.items:
        raise HTTPException(400, "empty items")
    if body.supplier_id:
        supplier = await db.scalar(select(ErpSupplier).where(
            ErpSupplier.tenant_id == tid,
            ErpSupplier.id == body.supplier_id,
            ErpSupplier.active.is_(True)))
        if not supplier:
            raise HTTPException(404, "supplier not found")
    product_ids = {item.product_id for item in body.items}
    products = {p.id: p for p in (await db.scalars(select(Product).where(
        Product.tenant_id == tid, Product.id.in_(product_ids)))).all()}
    missing = product_ids - products.keys()
    if missing:
        raise HTTPException(404, "product not found")
    variant_ids = {item.variant_id for item in body.items if item.variant_id}
    if variant_ids:
        variants = {v.id: v for v in (await db.scalars(
            select(ProductVariant).where(
                ProductVariant.tenant_id == tid,
                ProductVariant.id.in_(variant_ids)))).all()}
        for item in body.items:
            if item.variant_id and (
                    item.variant_id not in variants or
                    variants[item.variant_id].product_id != item.product_id):
                raise HTTPException(400, "variant does not belong to product")
    offer_id = ""
    if body.supplier_offer_id:
        offer = await db.scalar(select(ErpSupplierOffer).where(
            ErpSupplierOffer.tenant_id == tid,
            ErpSupplierOffer.id == body.supplier_offer_id,
            ErpSupplierOffer.status == "active"))
        if not offer:
            raise HTTPException(404, "supplier offer not found")
        offer_id = offer.id
        if not body.supplier_id and offer.supplier_id:
            body.supplier_id = offer.supplier_id
    total = 0
    for it in body.items:
        unit = it.unit_price_cents
        if unit is None:
            e = await _extra(db, tid, it.product_id)
            unit = e.purchase_price_cents if e else 0
        total += unit * it.qty
    po = ErpPurchaseOrder(tenant_id=tid, po_no=_po_no(_now()),
                          supplier_id=body.supplier_id,
                          supplier_offer_id=offer_id,
                          expected_at=body.expected_at, note=body.note,
                          total_cents=total)
    db.add(po)
    await db.flush()
    for it in body.items:
        unit = it.unit_price_cents
        if unit is None:
            e = await _extra(db, tid, it.product_id)
            unit = e.purchase_price_cents if e else 0
        db.add(ErpPurchaseItem(tenant_id=tid, purchase_order_id=po.id,
                               product_id=it.product_id,
                               variant_id=it.variant_id,
                               qty=it.qty, unit_price_cents=unit))
    record_audit(db, auth, action="purchase_order.created",
                 entity_type="purchase_order", entity_id=po.id,
                 after={"po_no": po.po_no, "item_count": len(body.items),
                        "total_cents": total})
    await db.commit()
    return {"ok": True, "po_no": po.po_no, "id": po.id}


class ReceiveItemIn(BaseModel):
    item_id: str
    qty: int = Field(gt=0)
    quality_status: Literal["accepted", "rejected"] = "accepted"
    lot_no: str = ""
    serial_numbers: list[str] = Field(default_factory=list)


class ReceiveIn(BaseModel):
    warehouse_id: str | None = None
    items: list[ReceiveItemIn] | None = None


@router.post("/purchase/orders/{po_id}/receive")
async def receive_purchase(po_id: str, body: ReceiveIn,
                           auth: AuthContext = Depends(_erp_operator),
                           db=Depends(get_db_erp)):
    """收货入库：把采购明细的未收数量入仓，联动库存 + 流水 + 主档。"""
    tid = auth.tenant_id
    po = await db.scalar(select(ErpPurchaseOrder).where(
        ErpPurchaseOrder.tenant_id == tid, ErpPurchaseOrder.id == po_id))
    if not po:
        raise HTTPException(404, "purchase order not found")
    if po.status in ("cancelled",):
        raise HTTPException(400, "po cancelled")
    items = (await db.scalars(select(ErpPurchaseItem).where(
        ErpPurchaseItem.tenant_id == tid,
        ErpPurchaseItem.purchase_order_id == po_id))).all()
    requested: dict[str, ReceiveItemIn] | None = None
    if body.items is not None:
        if not body.items:
            raise HTTPException(400, "empty receive items")
        requested = {}
        for entry in body.items:
            item_id = entry.item_id.strip()
            if not item_id:
                raise HTTPException(422, "item_id is required")
            if item_id in requested:
                raise HTTPException(400, "duplicate receive item")
            if entry.serial_numbers and (
                    len(entry.serial_numbers) != entry.qty or
                    len(set(entry.serial_numbers)) != len(entry.serial_numbers)):
                raise HTTPException(
                    422, "serial_numbers must be unique and match qty")
            requested[item_id] = entry
        known_ids = {item.id for item in items}
        if set(requested) - known_ids:
            raise HTTPException(404, "purchase item not found")
    wid = body.warehouse_id or await _default_warehouse(db, tid)
    await _require_active_warehouse(db, tid, wid)
    received_items = []
    for it in items:
        remain = it.qty - it.received_qty
        if remain <= 0:
            continue
        entry = None if requested is None else requested.get(it.id)
        receive_qty = remain if entry is None and requested is None else (
            entry.qty if entry else 0)
        if receive_qty <= 0:
            continue
        if receive_qty > remain:
            raise HTTPException(409, "receive quantity exceeds remaining quantity")
        quality_status = entry.quality_status if entry else "accepted"
        lot_no = entry.lot_no.strip() if entry else ""
        serial_numbers = entry.serial_numbers if entry else []
        # CAS 更新已收数量：并发重复收货只会有一个成功
        res = await db.execute(
            update(ErpPurchaseItem)
            .where(ErpPurchaseItem.tenant_id == tid,
                   ErpPurchaseItem.id == it.id,
                   (ErpPurchaseItem.received_qty + receive_qty)
                   <= ErpPurchaseItem.qty)
            .values(
                received_qty=ErpPurchaseItem.received_qty + receive_qty,
                accepted_qty=ErpPurchaseItem.accepted_qty + (
                    receive_qty if quality_status == "accepted" else 0),
                rejected_qty=ErpPurchaseItem.rejected_qty + (
                    receive_qty if quality_status == "rejected" else 0)))
        if res.rowcount == 0:
            await db.rollback()
            raise HTTPException(409, "duplicate receive")
        if quality_status == "accepted":
            await atomic_adjust_stock(
                db, tid, wid, it.product_id, it.variant_id, receive_qty,
                "purchase_in", "采购收货", ref_id=po.po_no, by=auth.user_id)
        db.add(ErpPurchaseInspection(
            tenant_id=tid, purchase_order_id=po.id, purchase_item_id=it.id,
            status=quality_status, received_qty=receive_qty,
            accepted_qty=receive_qty if quality_status == "accepted" else 0,
            rejected_qty=receive_qty if quality_status == "rejected" else 0,
            lot_no=lot_no, serial_numbers=serial_numbers,
            inspected_by=auth.user_id))
        received_items.append({"item_id": it.id, "qty": receive_qty,
                               "quality_status": quality_status,
                               "lot_no": lot_no,
                               "serial_numbers": serial_numbers})
    was_received = po.status == "received"
    po.status = "received" if all(
        it.received_qty >= it.qty for it in items) else "partial"
    if po.status == "received" and not was_received:
        po.received_at = _now()
    po.updated_at = _now()
    record_audit(db, auth, action="purchase_order.received",
                 entity_type="purchase_order", entity_id=po.id,
                 after={"status": po.status, "warehouse_id": wid})
    await enqueue_event(
        db, tenant_id=auth.tenant_id, event_type="purchase_order.received",
         idempotency_key=(f"purchase-order:{po.id}:received:"
                          f"{'-'.join(str(it.received_qty) for it in items)}"),
        aggregate_type="purchase_order", aggregate_id=po.id,
        payload={"po_id": po.id, "po_no": po.po_no, "supplier_id": po.supplier_id,
                 "status": po.status, "warehouse_id": wid,
                 "received_items": received_items,
                 "received_at": po.received_at.isoformat()
                 if po.received_at else None})
    await db.commit()
    return {"ok": True, "status": po.status}


@router.get("/purchase/supplier-performance")
async def supplier_performance(auth: AuthContext = Depends(get_auth),
                               db=Depends(get_db_erp)):
    """供应商履约看板：准时率、平均交期和当前逾期采购单。"""
    tid = auth.tenant_id
    suppliers = {s.id: s.name for s in
                 (await db.scalars(select(ErpSupplier).where(
                     ErpSupplier.tenant_id == tid))).all()}
    orders = (await db.scalars(select(ErpPurchaseOrder).where(
        ErpPurchaseOrder.tenant_id == tid,
        ErpPurchaseOrder.status != "cancelled",
        ErpPurchaseOrder.supplier_id != ""))).all()
    now = _now()
    metrics: dict[str, dict] = {}
    for po in orders:
        row = metrics.setdefault(po.supplier_id, {
            "supplier_id": po.supplier_id,
            "supplier_name": suppliers.get(po.supplier_id, ""),
            "orders": 0, "received": 0, "partial": 0, "overdue": 0,
            "on_time": 0, "lead_time_total_days": 0.0,
        })
        row["orders"] += 1
        if po.status == "received" and po.received_at:
            row["received"] += 1
            if po.expected_at and po.received_at <= po.expected_at:
                row["on_time"] += 1
            if po.confirmed_at:
                row["lead_time_total_days"] += (
                    po.received_at - po.confirmed_at).total_seconds() / 86400
        elif po.status == "partial":
            row["partial"] += 1
        if po.status in ("issued", "partial") and po.expected_at and po.expected_at < now:
            row["overdue"] += 1
    result = []
    for row in metrics.values():
        received = row.pop("received")
        on_time = row.pop("on_time")
        lead_total = row.pop("lead_time_total_days")
        row.update({
            "received": received,
            "on_time": on_time,
            "on_time_rate": round(on_time / received, 4) if received else 0.0,
            "avg_lead_time_days": round(lead_total / received, 2)
            if received else 0.0,
        })
        result.append(row)
    result.sort(key=lambda row: (-row["overdue"], -row["orders"],
                                 row["supplier_name"]))
    return {"suppliers": result}


@router.post("/purchase/orders/{po_id}/return")
async def return_purchase_items(
        po_id: str, body: PurchaseReturnIn,
        auth: AuthContext = Depends(_erp_operator), db=Depends(get_db_erp)):
    tid = auth.tenant_id
    po = await db.scalar(select(ErpPurchaseOrder).where(
        ErpPurchaseOrder.tenant_id == tid, ErpPurchaseOrder.id == po_id))
    if not po:
        raise HTTPException(404, "purchase order not found")
    if po.status not in ("partial", "received"):
        raise HTTPException(409, "purchase order has no received goods")
    purchase_items = (await db.scalars(select(ErpPurchaseItem).where(
        ErpPurchaseItem.tenant_id == tid,
        ErpPurchaseItem.purchase_order_id == po_id))).all()
    by_id = {item.id: item for item in purchase_items}
    requested = {}
    for entry in body.items:
        item_id = entry.item_id.strip()
        if not item_id or item_id in requested:
            raise HTTPException(400, "duplicate or empty return item")
        if item_id not in by_id:
            raise HTTPException(404, "purchase item not found")
        requested[item_id] = entry.qty
    warehouse_id = await _default_warehouse(db, tid)
    await _require_active_warehouse(db, tid, warehouse_id)
    returned_items = []
    total = 0
    for item_id, qty in requested.items():
        item = by_id[item_id]
        available = item.accepted_qty - item.returned_qty
        if qty > available:
            raise HTTPException(409, "return quantity exceeds received quantity")
        updated = await db.execute(
            update(ErpPurchaseItem)
            .where(ErpPurchaseItem.tenant_id == tid,
                   ErpPurchaseItem.id == item_id,
                   (ErpPurchaseItem.returned_qty + qty)
                   <= ErpPurchaseItem.accepted_qty)
            .values(returned_qty=ErpPurchaseItem.returned_qty + qty))
        if updated.rowcount == 0:
            await db.rollback()
            raise HTTPException(409, "return quantity changed concurrently")
        try:
            await atomic_adjust_stock(
                db, tid, warehouse_id, item.product_id, item.variant_id,
                -qty, "purchase_return", "采购退供", ref_id=po.po_no,
                by=auth.user_id)
        except InsufficientStockError as exc:
            await db.rollback()
            raise HTTPException(409, str(exc)) from exc
        returned_items.append({"item_id": item_id, "qty": qty})
        total += item.unit_price_cents * qty
    return_no = f"PR-{_now().strftime('%Y%m%d%H%M%S')}-{_uuid.uuid4().hex[:6]}"
    record = ErpPurchaseReturn(
        tenant_id=tid, purchase_order_id=po.id, return_no=return_no,
        reason=body.reason, items_json=returned_items, total_cents=total,
        created_by=auth.user_id)
    db.add(record)
    await db.flush()
    record_audit(db, auth, action="purchase_return.completed",
                 entity_type="purchase_return", entity_id=record.id,
                 after={"return_no": return_no, "total_cents": total})
    await enqueue_event(
        db, tenant_id=tid, event_type="purchase.return.completed",
        idempotency_key=f"purchase-return:{record.id}:completed",
        aggregate_type="purchase_order", aggregate_id=po.id,
        payload={"return_id": record.id, "return_no": return_no,
                 "po_id": po.id, "items": returned_items,
                 "total_cents": total})
    await db.commit()
    return {"id": record.id, "return_no": return_no, "status": record.status,
            "items": returned_items, "total_cents": total}


@router.get("/purchase/follow-ups")
async def list_supplier_follow_ups(status: str | None = Query(None),
                                   auth: AuthContext = Depends(get_auth),
                                   db=Depends(get_db_erp)):
    q = select(ErpSupplierFollowUpTask).where(
        ErpSupplierFollowUpTask.tenant_id == auth.tenant_id)
    if status:
        q = q.where(ErpSupplierFollowUpTask.status == status)
    rows = (await db.scalars(q.order_by(
        ErpSupplierFollowUpTask.created_at.desc()))).all()
    return {"tasks": [{
        "id": task.id, "run_id": task.run_id,
        "purchase_order_id": task.purchase_order_id,
        "supplier_id": task.supplier_id, "provider": task.provider,
        "status": task.status, "attempts": task.attempts,
        "max_attempts": task.max_attempts, "request": task.request_json,
        "result": task.result_json, "last_error": task.last_error,
        "available_at": task.available_at.isoformat(),
        "created_at": task.created_at.isoformat(),
    } for task in rows]}


@router.post("/purchase/follow-ups/{task_id}/retry")
async def retry_supplier_follow_up(task_id: str,
                                   auth: AuthContext = Depends(_erp_operator),
                                   db=Depends(get_db_erp)):
    task = await db.scalar(select(ErpSupplierFollowUpTask).where(
        ErpSupplierFollowUpTask.tenant_id == auth.tenant_id,
        ErpSupplierFollowUpTask.id == task_id))
    if not task:
        raise HTTPException(404, "follow-up task not found")
    if task.status not in ("failed", "awaiting_connector"):
        raise HTTPException(409, "follow-up task is not retryable")
    task.status = "queued"
    task.attempts = 0
    task.available_at = _now()
    task.last_error = ""
    record_audit(db, auth, action="supplier_follow_up.retried",
                 entity_type="supplier_follow_up_task", entity_id=task.id,
                 after={"status": task.status})
    await db.commit()
    return {"id": task.id, "status": task.status, "attempts": task.attempts}


@router.post("/purchase/patrol")
async def run_purchase_patrol(auth: AuthContext = Depends(_erp_operator),
                              db=Depends(get_db_erp)):
    """手动触发本租户采购到货逾期巡逻，逾期采购单升级为 Agent 跟进任务。"""
    from MAPstore.services.shop_erp.purchase_patrol import patrol_tenant_overdue
    n = await patrol_tenant_overdue(db, auth.tenant_id)
    await db.commit()
    return {"ok": True, "escalated": n}


@router.post("/purchase/orders/{po_id}/issue")
async def issue_purchase_order(po_id: str,
                               auth: AuthContext = Depends(_erp_operator),
                               db=Depends(get_db_erp)):
    po = await db.scalar(select(ErpPurchaseOrder).where(
        ErpPurchaseOrder.tenant_id == auth.tenant_id,
        ErpPurchaseOrder.id == po_id))
    if not po:
        raise HTTPException(404, "purchase order not found")
    if po.status != "draft":
        raise HTTPException(409, "only draft purchase orders can be issued")
    po.status = "issued"
    po.supplier_status = "submitted"
    po.issued_at = _now()
    record_audit(db, auth, action="purchase_order.issued",
                 entity_type="purchase_order", entity_id=po.id,
                 after={"status": po.status, "supplier_status": po.supplier_status})
    await enqueue_event(
        db, tenant_id=auth.tenant_id, event_type="purchase_order.issued",
        idempotency_key=f"purchase-order:{po.id}:issued",
        aggregate_type="purchase_order", aggregate_id=po.id,
        payload={"po_id": po.id, "po_no": po.po_no, "supplier_id": po.supplier_id})
    await db.commit()
    return {"ok": True, "status": po.status, "supplier_status": po.supplier_status}


@router.post("/purchase/orders/{po_id}/confirm")
async def confirm_purchase_order(po_id: str,
                                 auth: AuthContext = Depends(_erp_operator),
                                 db=Depends(get_db_erp)):
    po = await db.scalar(select(ErpPurchaseOrder).where(
        ErpPurchaseOrder.tenant_id == auth.tenant_id,
        ErpPurchaseOrder.id == po_id))
    if not po:
        raise HTTPException(404, "purchase order not found")
    if po.status != "issued":
        raise HTTPException(409, "only issued purchase orders can be confirmed")
    if not po.expected_at:
        from MAPstore.services.shop_erp.purchase_patrol import derive_expected_at
        po.expected_at = await derive_expected_at(db, po)
    po.supplier_status = "confirmed"
    po.confirmed_at = _now()
    record_audit(db, auth, action="purchase_order.confirmed",
                 entity_type="purchase_order", entity_id=po.id,
                 after={"supplier_status": po.supplier_status})
    await enqueue_event(
        db, tenant_id=auth.tenant_id, event_type="purchase_order.confirmed",
        idempotency_key=f"purchase-order:{po.id}:confirmed",
        aggregate_type="purchase_order", aggregate_id=po.id,
        payload={"po_id": po.id, "po_no": po.po_no, "supplier_id": po.supplier_id})
    await db.commit()
    return {"ok": True, "status": po.status, "supplier_status": po.supplier_status}


@router.post("/purchase/orders/{po_id}/cancel")
async def cancel_purchase_order(po_id: str,
                                auth: AuthContext = Depends(_erp_operator),
                                db=Depends(get_db_erp)):
    po = await db.scalar(select(ErpPurchaseOrder).where(
        ErpPurchaseOrder.tenant_id == auth.tenant_id,
        ErpPurchaseOrder.id == po_id))
    if not po:
        raise HTTPException(404, "purchase order not found")
    if po.status not in ("draft", "issued", "partial"):
        raise HTTPException(409, "purchase order cannot be cancelled")
    po.status = "cancelled"
    po.supplier_status = "cancelled"
    po.cancelled_at = _now()
    record_audit(db, auth, action="purchase_order.cancelled",
                 entity_type="purchase_order", entity_id=po.id,
                 after={"status": po.status})
    await enqueue_event(
        db, tenant_id=auth.tenant_id, event_type="purchase_order.cancelled",
        idempotency_key=f"purchase-order:{po.id}:cancelled",
        aggregate_type="purchase_order", aggregate_id=po.id,
        payload={"po_id": po.id, "po_no": po.po_no, "supplier_id": po.supplier_id})
    await db.commit()
    return {"ok": True, "status": po.status}


# ============================================================
# 5. 数据采集（Agent 解析字段，失败降级）
# ============================================================
class CollectionCreate(BaseModel):
    source_channel: str = "self"
    source_url: str = ""
    raw_text: str = ""        # 抓取到的文本（第一期由调用方传入）


@router.post("/collection/tasks")
async def create_collection_task(body: CollectionCreate,
                                 auth: AuthContext = Depends(_erp_operator),
                                 db=Depends(get_db_erp)):
    tid = auth.tenant_id
    if body.source_url:
        # 幂等：同 URL 存在有效任务（未失败）则拒绝（DB 部分唯一索引兜底）
        dup = await db.scalar(select(ErpCollectionTask).where(
            ErpCollectionTask.tenant_id == tid,
            ErpCollectionTask.source_url == body.source_url,
            ErpCollectionTask.status.in_(
                ["pending", "processing", "succeeded"])))
        if dup:
            raise HTTPException(409, "collection task already exists")
    task = ErpCollectionTask(tenant_id=tid, source_channel=body.source_channel,
                             source_url=body.source_url)
    db.add(task)
    await db.flush()
    parsed = await erp_ai.parse_collection(tid, db, body.raw_text) \
        if body.raw_text else None
    product_id = ""
    if parsed and parsed.get("name"):
        p = Product(tenant_id=tid, name=parsed["name"][:255],
                    description=parsed.get("description", "")[:2000] or "",
                    price_cents=int(parsed.get("price_cents", 0) or 0),
                    currency=parsed.get("currency", "USD"),
                    image_url=(parsed.get("images") or [""])[0][:512])
        await _set_product_slug(db, p)
        db.add(p)
        await db.flush()
        product_id = p.id
        await _ensure_extra(db, tid, product_id)
        e = await _extra(db, tid, product_id)
        e.source_channel = body.source_channel
        e.source_url = body.source_url
        e.tags = list((parsed.get("specs") or {}).keys())
        task.status = "succeeded"
    else:
        task.status = "failed"
        task.error = "无法解析商品字段(Agent 不可用或内容不足),可稍后重试"
    task.product_id = product_id
    task.result_json = parsed or {}
    await db.commit()
    return {"ok": True, "id": task.id, "status": task.status,
            "product_id": product_id}


@router.get("/collection/tasks")
async def list_collection_tasks(status: str | None = Query(None),
                                page: int = Query(1, ge=1),
                                page_size: int = Query(20, ge=1, le=100),
                                auth: AuthContext = Depends(get_auth),
                                db=Depends(get_db_erp)):
    q = select(ErpCollectionTask).where(
        ErpCollectionTask.tenant_id == auth.tenant_id)
    if status:
        q = q.where(ErpCollectionTask.status == status)
    total = await db.scalar(select(func.count()).select_from(q.subquery()))
    rows = (await db.scalars(q.order_by(ErpCollectionTask.created_at.desc())
                             .offset((page - 1) * page_size)
                             .limit(page_size))).all()
    return {"total": total, "page": page, "page_size": page_size, "tasks": [{
        "id": t.id, "source_channel": t.source_channel,
        "source_url": t.source_url, "status": t.status,
        "product_id": t.product_id, "error": t.error,
        "created_at": t.created_at.isoformat()} for t in rows]}


# ============================================================
# 6. 数据搬家（自有店铺间复制）
# ============================================================
class MigrationCreate(BaseModel):
    name: str = ""
    source_product_ids: list[str]
    target_category_id: str = ""


@router.post("/migration/tasks")
async def create_migration_task(body: MigrationCreate,
                                auth: AuthContext = Depends(_erp_operator),
                                db=Depends(get_db_erp)):
    tid = auth.tenant_id
    if not body.source_product_ids:
        raise HTTPException(400, "empty products")
    src = (await db.scalars(select(Product).where(
        Product.tenant_id == tid,
        Product.id.in_(body.source_product_ids)))).all()
    src_map = {p.id: p for p in src}
    if body.target_category_id:
        cat = await db.scalar(select(ShopCategory).where(
            ShopCategory.tenant_id == tid,
            ShopCategory.id == body.target_category_id))
        if not cat:
            raise HTTPException(404, "target category not found")
    task = ErpMigrationTask(tenant_id=tid,
                            name=body.name or f"搬家 {_now():%m-%d %H:%M}",
                            source_product_ids=body.source_product_ids,
                            target_category_id=body.target_category_id)
    db.add(task)
    await db.flush()
    task_name = task.name
    created_ids: list[str] = []
    try:
        migrated = 0
        for pid in body.source_product_ids:
            p = src_map.get(pid)
            if not p:
                continue
            np = Product(tenant_id=tid, name=p.name, description=p.description,
                         names=p.names, image_url=p.image_url,
                         price_cents=p.price_cents, currency=p.currency,
                         stock=0, safety_stock=p.safety_stock,
                         weight_g=p.weight_g, option_names=p.option_names,
                         category_id=body.target_category_id, active=False)
            await _set_product_slug(db, np)
            db.add(np)
            await db.flush()
            created_ids.append(np.id)
            # 复制规格
            for v in (await db.scalars(select(ProductVariant).where(
                    ProductVariant.tenant_id == tid,
                    ProductVariant.product_id == pid))).all():
                db.add(ProductVariant(tenant_id=tid, product_id=np.id,
                                      sku=v.sku, options=v.options,
                                      price_cents=v.price_cents, stock=0,
                                      safety_stock=v.safety_stock,
                                      weight_g=v.weight_g,
                                      image_url=v.image_url, active=False))
            migrated += 1
        task.status = "succeeded"
        task.migrated_count = migrated
        task.result_json = {"created_product_ids": created_ids}
        await db.commit()
    except Exception as e:  # noqa: BLE001 —— 整体回滚，失败任务可见
        log.exception("migration failed")
        await db.rollback()
        db.add(ErpMigrationTask(tenant_id=tid, name=task_name,
                                source_product_ids=body.source_product_ids,
                                target_category_id=body.target_category_id,
                                status="failed",
                                error=str(e)[:2000]))
        await db.commit()
        raise HTTPException(500, "migration failed")
    return {"ok": True, "id": task.id, "migrated_count": migrated}


@router.get("/migration/tasks")
async def list_migration_tasks(page: int = Query(1, ge=1),
                                page_size: int = Query(20, ge=1, le=100),
                                auth: AuthContext = Depends(get_auth),
                                db=Depends(get_db_erp)):
    q = select(ErpMigrationTask).where(
        ErpMigrationTask.tenant_id == auth.tenant_id)
    total = await db.scalar(select(func.count()).select_from(q.subquery()))
    rows = (await db.scalars(q.order_by(ErpMigrationTask.created_at.desc())
                             .offset((page - 1) * page_size)
                             .limit(page_size))).all()
    return {"total": total, "page": page, "page_size": page_size, "tasks": [{
        "id": t.id, "name": t.name, "status": t.status,
        "migrated_count": t.migrated_count, "error": t.error,
        "created_at": t.created_at.isoformat()} for t in rows]}


# ============================================================
# 7. 刊登上货（Agent 生成 listing 文案，失败降级）
# ============================================================
class ListingCreate(BaseModel):
    product_id: str
    action: str = "publish"       # publish/update/unpublish
    target_channel: str = "self"
    plan_time: datetime | None = None
    lang: str = "en"
    languages: list[str] = Field(default_factory=list)  # 多语种批量，如 ["en","ja","ko"]


async def _create_listing_task(body: ListingCreate,
                               auth: AuthContext,
                               db, attempts: int = 0):
    tid = auth.tenant_id
    p = await db.scalar(select(Product).where(
        Product.tenant_id == tid, Product.id == body.product_id))
    if not p:
        raise HTTPException(404, "product not found")
    if body.action not in ("publish", "update", "unpublish"):
        raise HTTPException(400, "bad action")
    channel = body.target_channel.strip().lower() or "self"
    listing = await db.scalar(select(ErpChannelListing).where(
        ErpChannelListing.tenant_id == tid,
        ErpChannelListing.product_id == body.product_id,
        ErpChannelListing.channel == channel))
    if listing is None:
        listing = ErpChannelListing(tenant_id=tid, product_id=body.product_id,
                                    channel=channel)
        db.add(listing)
        await db.flush()
    listing.status = "publishing"
    listing.last_error = ""
    # 幂等：同一商品同一动作存在未完成/已成功的任务则拒绝
    dup = await db.scalar(select(ErpListingTask).where(
        ErpListingTask.tenant_id == tid,
        ErpListingTask.product_id == body.product_id,
        ErpListingTask.action == body.action,
        ErpListingTask.status.in_(["pending", "processing", "succeeded"])))
    if dup:
        raise HTTPException(409, "listing task already exists")
    task = ErpListingTask(tenant_id=tid, product_id=body.product_id,
                          target_channel=channel,
                          action=body.action, plan_time=body.plan_time)
    db.add(task)
    await db.flush()
    task_id = task.id
    task.status = "processing"
    task.attempts = attempts + 1
    task.last_started_at = _now()
    try:
        if body.action == "publish":
            # 品类名（而非 ID）注入 prompt，提升文案质量
            cat_name = ""
            if p.category_id:
                cat = await db.scalar(select(ShopCategory).where(
                    ShopCategory.tenant_id == tid,
                    ShopCategory.id == p.category_id))
                cat_name = cat.name if cat else ""
            # Agent 逐语种生成 listing 文案；每语种失败用商品名兜底
            langs = list(dict.fromkeys(body.languages or [body.lang]))
            texts: dict = {}
            names_out: dict = dict(p.names or {})
            desc_out: dict = dict(p.descriptions or {})
            for lg in langs:
                ai_text = await erp_ai.generate_listing_text(
                    tid, db, p.name, cat_name,
                    {"price": p.price_cents, "stock": p.stock}, lang=lg)
                title = (ai_text.get("title") if ai_text and
                         ai_text.get("title") else p.name)
                bullets = ai_text.get("bullets", []) if ai_text else []
                texts[lg] = {"title": title, "bullets": bullets}
                names_out[lg] = title
                if bullets:
                    desc_out[lg] = "\n".join(f"• {b}" for b in bullets)
            task.result_json = texts
            # 真正上货：写回自有 shop 商品库（多语言标题/卖点 + 上架）
            p.names = names_out
            p.descriptions = desc_out
            # 上架前置校验：缺售价/分类不允许上架
            _validate_listing_ready(name=p.name, price_cents=p.price_cents,
                                    category_id=p.category_id, active=True)
            p.active = True
            task.status = "succeeded"
            task.completed_at = _now()
            listing.status = "published"
            listing.last_synced_at = _now()
        elif body.action == "unpublish":
            p.active = False
            task.status = "succeeded"
            task.completed_at = _now()
            listing.status = "unpublished"
            listing.last_synced_at = _now()
        else:
            task.status = "succeeded"
            task.completed_at = _now()
            listing.status = "published"
            listing.last_synced_at = _now()
        await enqueue_event(
            db, tenant_id=tid, event_type="listing.completed",
            idempotency_key=f"listing-task:{task.id}:completed",
            aggregate_type="listing_task", aggregate_id=task.id,
            payload={"product_id": body.product_id, "channel": channel,
                     "action": body.action, "status": task.status})
        record_audit(db, auth, action="listing.completed",
                     entity_type="listing_task", entity_id=task.id,
                     after={"product_id": body.product_id, "channel": channel,
                            "action": body.action, "status": task.status})
        await db.commit()
        await invalidate_prefix(f"cat:list:{tid}|")
        await invalidate_prefix("cat:tree:")
    except Exception as e:  # noqa: BLE001 —— 整体回滚，失败任务可见
        log.exception("listing failed")
        await db.rollback()
        db.add(ErpListingTask(tenant_id=tid, product_id=body.product_id,
                              target_channel=channel, action=body.action,
                              plan_time=body.plan_time,
                              status="failed", attempts=attempts + 1,
                              last_started_at=_now(), error=str(e)[:2000]))
        failed_listing = await db.scalar(select(ErpChannelListing).where(
            ErpChannelListing.tenant_id == tid,
            ErpChannelListing.product_id == body.product_id,
            ErpChannelListing.channel == channel))
        if failed_listing is None:
            failed_listing = ErpChannelListing(
                tenant_id=tid, product_id=body.product_id, channel=channel)
            db.add(failed_listing)
        failed_listing.status = "failed"
        failed_listing.last_error = str(e)[:2000]
        record_audit(db, auth, action="listing.failed",
                     entity_type="listing_task", entity_id=task_id,
                     after={"product_id": body.product_id, "channel": channel,
                            "error": str(e)[:2000]})
        await db.commit()
        raise HTTPException(500, "listing failed")
    primary = next((v for v in task.result_json.values()), {}) \
        if isinstance(task.result_json, dict) else {}
    return {"ok": True, "id": task.id, "status": task.status,
            "listing": primary, "languages": list(task.result_json.keys())
            if isinstance(task.result_json, dict) else [],
            "published": task.status == "succeeded", "target": "own_shop"}


@router.post("/listing/tasks")
async def create_listing_task(body: ListingCreate,
                              auth: AuthContext = Depends(_erp_operator),
                              db=Depends(get_db_erp)):
    return await _create_listing_task(body, auth, db)


@router.post("/listing/tasks/{task_id}/retry")
async def retry_listing_task(task_id: str,
                             auth: AuthContext = Depends(_erp_operator),
                             db=Depends(get_db_erp)):
    """重试失败刊登任务；新任务保留同一商品、动作和渠道。"""
    task = await db.scalar(select(ErpListingTask).where(
        ErpListingTask.tenant_id == auth.tenant_id,
        ErpListingTask.id == task_id))
    if not task:
        raise HTTPException(404, "listing task not found")
    if task.status != "failed":
        raise HTTPException(409, "only failed tasks can be retried")
    if task.attempts >= task.max_attempts:
        raise HTTPException(409, "listing task retry limit reached")
    return await _create_listing_task(
        ListingCreate(product_id=task.product_id, action=task.action,
                      target_channel=task.target_channel), auth, db,
        attempts=task.attempts)


@router.get("/listing/tasks")
async def list_listing_tasks(status: str | None = Query(None),
                             page: int = Query(1, ge=1),
                             page_size: int = Query(20, ge=1, le=100),
                             auth: AuthContext = Depends(get_auth),
                             db=Depends(get_db_erp)):
    q = select(ErpListingTask).where(
        ErpListingTask.tenant_id == auth.tenant_id)
    if status:
        q = q.where(ErpListingTask.status == status)
    total = await db.scalar(select(func.count()).select_from(q.subquery()))
    rows = (await db.scalars(q.order_by(ErpListingTask.created_at.desc())
                             .offset((page - 1) * page_size)
                             .limit(page_size))).all()
    return {"total": total, "page": page, "page_size": page_size, "tasks": [{
        "id": t.id, "product_id": t.product_id, "action": t.action,
         "target_channel": t.target_channel, "status": t.status,
         "attempts": t.attempts, "max_attempts": t.max_attempts,
         "published": t.status == "succeeded",
        "target": "own_shop" if t.status == "succeeded" else None,
        "plan_time": t.plan_time.isoformat() if t.plan_time else None,
        "result_json": t.result_json,
         "created_at": t.created_at.isoformat()} for t in rows]}


# ============================================================
# 8. 打单发货（service 会话跨租户读买家订单）
# ============================================================
async def _merchant_orders(db_service, tid: str):
    """本商户店铺的待发货订单（商品归属本商户租户）。

    B2-3 起判据是两条而非一条：

    1. 状态在 ``SHIPPABLE_STATUSES`` 内——**必须含 partially_shipped**，否则
       部分发货之后剩下的货永远建不了第二个批次，发不出去。
    2. 确实还有未发的行（``shipped_qty < qty``）。只看状态的话，已全发但被部分
       退款的订单（状态是 partially_refunded）会一直挂在待发货列表里刷存在感。
    """
    rows = await db_service.execute(
        select(Order, OrderItem)
        .join(OrderItem, OrderItem.order_id == Order.id)
        .join(Product, Product.id == OrderItem.product_id)
        .where(Order.status.in_(list(osm.SHIPPABLE_STATUSES)),
               OrderItem.shipped_qty < OrderItem.qty,
               Order.is_test.is_(False),
               Product.tenant_id == tid)
        .distinct(Order.id)
        .order_by(Order.id, Order.created_at.desc()))
    seen = {}
    for o, oi in rows.all():
        seen.setdefault(o.id, o)
    return list(seen.values())


@router.get("/fulfillment/orders")
async def fulfillment_orders(auth: AuthContext = Depends(get_auth),
                             db=Depends(get_db_erp)):
    """待打单订单列表（本商户店铺的 paid 订单）。"""
    async with session_factory() as s:
        orders = await _merchant_orders(s, auth.tenant_id)
        ids = [o.id for o in orders]
        items = (await s.scalars(select(OrderItem).where(
            OrderItem.order_id.in_(ids)))).all()
        by_order = {}
        for i in items:
            by_order.setdefault(i.order_id, []).append({
                "product_name": i.product_name, "qty": i.qty,
                "variant_label": i.variant_label,
                "unit_price_cents": i.unit_price_cents})
    return {"orders": [{
        "id": o.id, "order_no": o.order_no, "status": o.status,
        "total_cents": o.total_cents, "currency": o.currency,
        "address": o.address, "created_at": o.created_at.isoformat(),
        "items": by_order.get(o.id, [])} for o in orders]}


def _batch_lines_conflict(open_line_ids: set, requested: list) -> bool:
    """该订单是否已被在途批次占用（B2-4 按行判，不再一刀切按订单判）。

    整单（空 ``order_item_id``）与任何行都冲突：一张「整单拣货」的单子已经把
    这单全部的货认领走了，再开一张单会让仓库拣两遍。两边都指定行时，只有行
    真正重叠才算冲突——把同一订单的不同行分到两个批次是**合法的拆单发货**，
    一刀切拒绝会让部分发货在 ERP 侧根本走不通。

    注：这道闸是操作层面的防重，不是资金/库存安全网——真正的安全网是
    ``_shipping_plan`` 按剩余量判超发，即便这里放过了也不会多发货。
    """
    if not open_line_ids:
        return False
    if "" in open_line_ids:
        return True
    wanted = {(ln.get("order_item_id") or "") for ln in requested}
    if not wanted or "" in wanted:
        return True
    return bool(wanted & open_line_ids)


class BatchCreate(BaseModel):
    order_ids: list[str] = []          # 整批默认承运商时使用的订单列表
    carrier: str = ""                  # 整批默认承运商 id（items 未提供时生效）
    items: list[dict] = []             # 订单级承运商：[{order_id, carrier(id)}]
    name: str = ""
    note: str = ""


@router.post("/fulfillment/batches")
async def create_fulfillment_batch(body: BatchCreate,
                                   auth: AuthContext = Depends(_erp_operator),
                                   db=Depends(get_db_erp)):
    # 归一化：优先用 items（订单级承运商），否则用 order_ids + 整批 carrier
    if body.items:
        # lines 可选：[{order_item_id, qty}]。省略＝整单，与既有行为一致。
        items_in = [{"order_id": it.get("order_id"),
                     "carrier": (it.get("carrier") or ""),
                     "lines": list(it.get("lines") or [])}
                    for it in body.items]
    else:
        items_in = [{"order_id": oid, "carrier": body.carrier, "lines": []}
                    for oid in body.order_ids]
    items_in = [it for it in items_in if it["order_id"]]
    if not items_in:
        raise HTTPException(400, "empty orders")
    order_ids_in = [it["order_id"] for it in items_in]
    if len(set(order_ids_in)) != len(order_ids_in):
        raise HTTPException(400, "duplicate orders")
    async with session_factory() as s:
        orders = await _merchant_orders(s, auth.tenant_id)
        valid = {o.id: o for o in orders if o.id in order_ids_in}
        missing = [i for i in order_ids_in if i not in valid]
        if missing:
            raise HTTPException(400, f"orders not shippable: {missing}")
        # 锁住订单行，把“检查未入批次”和“创建批次”放在同一事务，
        # 避免两个并发请求同时通过应用层查重。
        await s.execute(select(Order.id).where(
            Order.id.in_(order_ids_in)).with_for_update())
        existing = (await s.scalars(select(ErpFulfillmentItem).where(
            ErpFulfillmentItem.tenant_id == auth.tenant_id,
            ErpFulfillmentItem.order_id.in_(order_ids_in),
            ErpFulfillmentItem.status.in_(["pending", "printed"])))).all()
        open_lines: dict[str, set] = {}
        for row in existing:
            open_lines.setdefault(row.order_id, set()).add(
                row.order_item_id or "")
        for it in items_in:
            if _batch_lines_conflict(open_lines.get(it["order_id"], set()),
                                     it["lines"]):
                raise HTTPException(409, "order already in a batch")
        # 批次级承运商：全同则取该值，否则标记混合（__mixed__）
        carriers_seen = {it["carrier"] for it in items_in}
        batch_carrier = carriers_seen.pop() if len(carriers_seen) == 1 else "__mixed__"
        batch = ErpFulfillmentBatch(
            tenant_id=auth.tenant_id,
            name=body.name or f"批次 {_now():%m-%d %H:%M}",
            carrier=batch_carrier, note=body.note,
            order_count=len(order_ids_in))
        s.add(batch)
        await s.flush()
        for it in items_in:
            oid = it["order_id"]
            # 指定行时一行一条，拣货单据此打印「拣哪几件」；不指定仍是一单一条
            # （空 order_item_id ＝整单），与存量形态一致。
            specs = ([{"order_item_id": ln.get("order_item_id") or "",
                       "qty": int(ln.get("qty") or 0)} for ln in it["lines"]]
                     or [{"order_item_id": "", "qty": 0}])
            for spec in specs:
                s.add(ErpFulfillmentItem(
                    tenant_id=auth.tenant_id, batch_id=batch.id,
                    order_id=oid, order_no=valid[oid].order_no,
                    carrier=it["carrier"],
                    order_item_id=spec["order_item_id"], qty=spec["qty"]))
        record_audit(s, auth, action="fulfillment_batch.created",
                     entity_type="fulfillment_batch", entity_id=batch.id,
                     after={"order_count": len(order_ids_in),
                            "mixed_carrier": batch_carrier == "__mixed__"})
        await s.commit()
        batch_id = batch.id
    return {"ok": True, "id": batch_id, "order_count": len(order_ids_in)}


# ============================================================
# 8.5 物流承运商主数据（支持多家，打单时订单级分派不同物流商）
# ============================================================

class CarrierCreate(BaseModel):
    code: str = ""
    name: str
    type: str = "express"          # express/line/rail/sea/air
    api_type: str = "manual"       # manual/4px/yuntu/sf/...
    tracking_url: str = ""
    is_active: bool = True
    sort_order: int = 0
    config: str = ""


class CarrierUpdate(BaseModel):
    code: str | None = None
    name: str | None = None
    type: str | None = None
    api_type: str | None = None
    tracking_url: str | None = None
    is_active: bool | None = None
    sort_order: int | None = None
    config: str | None = None


@router.get("/carriers")
async def list_carriers(auth: AuthContext = Depends(get_auth),
                        db=Depends(get_db_erp)):
    rows = (await db.scalars(select(ErpCarrier).where(
        ErpCarrier.tenant_id == auth.tenant_id)
        .order_by(ErpCarrier.is_active.desc(), ErpCarrier.sort_order,
                  ErpCarrier.created_at))).all()
    return {"carriers": [{
        "id": c.id, "code": c.code, "name": c.name, "type": c.type,
        "api_type": c.api_type, "tracking_url": c.tracking_url,
        "is_active": c.is_active, "sort_order": c.sort_order,
        "config": c.config} for c in rows]}


@router.post("/carriers")
async def create_carrier(body: CarrierCreate,
                         auth: AuthContext = Depends(_erp_operator),
                         db=Depends(get_db_erp)):
    if not body.name or not body.name.strip():
        raise HTTPException(400, "name required")
    code = body.code.strip()
    if not code:
        code = f"CARRIER_{_uuid.uuid4().hex[:8].upper()}"
    clash = await db.scalar(select(ErpCarrier).where(
        ErpCarrier.tenant_id == auth.tenant_id, ErpCarrier.code == code))
    if clash:
        raise HTTPException(409, f"carrier code exists: {code}")
    c = ErpCarrier(
        tenant_id=auth.tenant_id, code=code, name=body.name.strip(),
        type=body.type, api_type=body.api_type,
        tracking_url=body.tracking_url, is_active=body.is_active,
        sort_order=body.sort_order, config=body.config)
    db.add(c)
    await db.flush()
    cid = c.id
    record_audit(db, auth, action="carrier.created",
                 entity_type="carrier", entity_id=cid,
                 after={"code": code, "name": body.name})
    await db.commit()
    return {"ok": True, "id": cid, "code": code}


@router.patch("/carriers/{carrier_id}")
async def update_carrier(carrier_id: str, body: CarrierUpdate,
                         auth: AuthContext = Depends(_erp_operator),
                         db=Depends(get_db_erp)):
    c = await db.scalar(select(ErpCarrier).where(
        ErpCarrier.tenant_id == auth.tenant_id, ErpCarrier.id == carrier_id))
    if not c:
        raise HTTPException(404, "carrier not found")
    data = body.model_dump(exclude_unset=True)
    if "name" in data and (not data["name"] or not data["name"].strip()):
        raise HTTPException(400, "name required")
    if "code" in data and data["code"]:
        nc = data["code"].strip()
        if nc != c.code:
            clash = await db.scalar(select(ErpCarrier).where(
                ErpCarrier.tenant_id == auth.tenant_id,
                ErpCarrier.code == nc, ErpCarrier.id != carrier_id))
            if clash:
                raise HTTPException(409, f"carrier code exists: {nc}")
            data["code"] = nc
    if "name" in data:
        data["name"] = data["name"].strip()
    for k, v in data.items():
        setattr(c, k, v)
    c.updated_at = _now()
    record_audit(db, auth, action="carrier.updated",
                 entity_type="carrier", entity_id=carrier_id,
                 after={"fields": list(data.keys())})
    await db.commit()
    return {"ok": True}


@router.delete("/carriers/{carrier_id}")
async def delete_carrier(carrier_id: str,
                         auth: AuthContext = Depends(_erp_operator),
                         db=Depends(get_db_erp)):
    c = await db.scalar(select(ErpCarrier).where(
        ErpCarrier.tenant_id == auth.tenant_id, ErpCarrier.id == carrier_id))
    if not c:
        raise HTTPException(404, "carrier not found")
    used = await db.scalar(select(ErpFulfillmentItem).where(
        ErpFulfillmentItem.tenant_id == auth.tenant_id,
        ErpFulfillmentItem.carrier == c.id,
        ErpFulfillmentItem.status.in_(["pending", "printed"])).limit(1))
    if used:
        raise HTTPException(409, "carrier in use by pending batches")
    await db.delete(c)
    record_audit(db, auth, action="carrier.deleted",
                 entity_type="carrier", entity_id=carrier_id, after={})
    await db.commit()
    return {"ok": True}


@router.get("/fulfillment/batches")
async def list_fulfillment_batches(auth: AuthContext = Depends(get_auth),
                                   db=Depends(get_db_erp)):
    rows = (await db.scalars(select(ErpFulfillmentBatch).where(
        ErpFulfillmentBatch.tenant_id == auth.tenant_id)
        .order_by(ErpFulfillmentBatch.created_at.desc()).limit(100))).all()
    carriers = {c.id: c.name for c in (await db.scalars(select(ErpCarrier).where(
        ErpCarrier.tenant_id == auth.tenant_id))).all()}
    return {"batches": [{
        "id": b.id, "name": b.name, "carrier": b.carrier,
        "carrier_name": ("多家" if b.carrier == "__mixed__"
                         else carriers.get(b.carrier, b.carrier or "—")),
        "status": b.status,
        "order_count": b.order_count, "print_count": b.print_count,
        "created_at": b.created_at.isoformat()} for b in rows]}


@router.get("/fulfillment/batches/{batch_id}")
async def fulfillment_batch_detail(batch_id: str,
                                   auth: AuthContext = Depends(get_auth),
                                   db=Depends(get_db_erp)):
    tid = auth.tenant_id
    b = await db.scalar(select(ErpFulfillmentBatch).where(
        ErpFulfillmentBatch.tenant_id == tid,
        ErpFulfillmentBatch.id == batch_id))
    if not b:
        raise HTTPException(404, "batch not found")
    items = (await db.scalars(select(ErpFulfillmentItem).where(
        ErpFulfillmentItem.tenant_id == tid,
        ErpFulfillmentItem.batch_id == batch_id))).all()
    carriers = {c.id: c.name for c in (await db.scalars(select(ErpCarrier).where(
        ErpCarrier.tenant_id == tid))).all()}
    async with session_factory() as s:
        orders = {o.id: o for o in (await s.scalars(select(Order).where(
            Order.id.in_([i.order_id for i in items])))).all()}
        order_items = {}
        for oi in (await s.scalars(select(OrderItem).where(
                OrderItem.order_id.in_([i.order_id for i in items])))).all():
            order_items.setdefault(oi.order_id, []).append({
                "product_name": oi.product_name, "qty": oi.qty,
                "variant_label": oi.variant_label,
                "variant_sku": oi.variant_sku,
                "product_id": oi.product_id, "variant_id": oi.variant_id})
    detail = []
    for i in items:
        o = orders.get(i.order_id)
        detail.append({
            "order_id": i.order_id, "order_no": i.order_no,
            "status": i.status, "tracking_no": i.tracking_no,
            "carrier": i.carrier,
            "carrier_name": carriers.get(i.carrier, i.carrier or "—"),
            "address": o.address if o else {},
            "items": order_items.get(i.order_id, []),
            "total_cents": o.total_cents if o else 0,
        })
    return {"batch": {"id": b.id, "name": b.name, "carrier": b.carrier,
                      "carrier_name": ("多家" if b.carrier == "__mixed__"
                                       else carriers.get(b.carrier, b.carrier or "—")),
                      "status": b.status, "order_count": b.order_count,
                      "print_count": b.print_count},
            "orders": detail}


@router.post("/fulfillment/batches/{batch_id}/cancel")
async def cancel_fulfillment_batch(batch_id: str,
                                    auth: AuthContext = Depends(_erp_operator),
                                   db=Depends(get_db_erp)):
    """取消未发货批次：删除批次与行项，订单回到可打单池。"""
    tid = auth.tenant_id
    b = await db.scalar(select(ErpFulfillmentBatch).where(
        ErpFulfillmentBatch.tenant_id == tid,
        ErpFulfillmentBatch.id == batch_id))
    if not b:
        raise HTTPException(404, "batch not found")
    if b.status == "shipped":
        raise HTTPException(400, "已发货批次不可取消")
    items = (await db.scalars(select(ErpFulfillmentItem).where(
        ErpFulfillmentItem.tenant_id == tid,
        ErpFulfillmentItem.batch_id == batch_id))).all()
    for i in items:
        await db.delete(i)
    await db.delete(b)
    record_audit(db, auth, action="fulfillment_batch.cancelled",
                 entity_type="fulfillment_batch", entity_id=batch_id,
                 after={"order_count": len(items)})
    await db.commit()
    return {"ok": True}


class ShipLineIn(BaseModel):
    order_item_id: str
    qty: int = Field(..., ge=1)


class ShipParcelIn(BaseModel):
    """一次发货动作＝一个包裹。``items`` 省略表示把该单剩余未发的全部发出。"""

    tracking_no: str = ""
    carrier: str = ""
    items: list[ShipLineIn] = Field(default_factory=list)


class ShipIn(BaseModel):
    tracking: dict[str, ShipParcelIn] = Field(default_factory=dict)

    @field_validator("tracking", mode="before")
    @classmethod
    def _accept_legacy_shape(cls, v):
        """旧形状 ``{order_id: "TRK123"}`` 继续可用＝整单发货、无行级子集。

        ERP 前端与既有集成都在发这个形状。改成必填对象会**当场打断发货**，
        而发货是不能停的动作——兼容成本远低于协调所有调用方同时升级。
        """
        if not isinstance(v, dict):
            return v
        return {k: ({"tracking_no": val} if isinstance(val, str) else val)
                for k, val in v.items()}


def _shipping_plan(lines: list, parcel: ShipParcelIn) -> list[tuple]:
    """算出本次要发的 ``[(OrderItem, qty), ...]``；超发抛 ``ValueError``。

    ``parcel.items`` 为空＝把该单**剩余未发**的全部发出（旧行为，也是整单发货
    的自然表达）。剩余量取 ``qty - shipped_qty``，不是 ``qty``——否则对已部分
    发货的订单再发一次会把整单的量又发一遍。

    超发必须挡在写库之前：一旦 ``shipped_qty > qty``，行级派生会算出订单已全
    发，而实际还有货没出库，且库存被多扣了一笔。
    """
    by_id = {line.id: line for line in lines}
    remaining = {line.id: max(0, int(line.qty or 0) - int(line.shipped_qty or 0))
                 for line in lines}

    if not parcel.items:
        return [(by_id[lid], qty) for lid, qty in remaining.items() if qty > 0]

    plan: list[tuple] = []
    wanted: dict[str, int] = {}
    for want in parcel.items:
        wanted[want.order_item_id] = wanted.get(want.order_item_id, 0) + want.qty
    for line_id, qty in wanted.items():
        if line_id not in by_id:
            raise ValueError(f"order item {line_id} not in this order")
        if qty > remaining[line_id]:
            raise ValueError(
                f"order item {line_id}: ship {qty} but only "
                f"{remaining[line_id]} left unshipped")
        plan.append((by_id[line_id], qty))
    return plan


@router.post("/fulfillment/batches/{batch_id}/ship")
async def ship_batch(batch_id: str, body: ShipIn,
                     auth: AuthContext = Depends(_erp_operator),
                     db=Depends(get_db_erp)):
    """标记发货：建 Shipment + 改 Order.status=shipped + 扣 ERP 库存。

    单 service 会话单事务：批次/行项/订单/Shipment/库存/流水要么全部成功，
    要么全部回滚。任一步失败（含超卖）不会留下"已发货未扣库存"的半成品。
    """
    tid = auth.tenant_id
    b = await db.scalar(select(ErpFulfillmentBatch).where(
        ErpFulfillmentBatch.tenant_id == tid,
        ErpFulfillmentBatch.id == batch_id))
    if not b:
        raise HTTPException(404, "batch not found")
    async with session_factory() as s:
        try:
            # service 会话不受 RLS 限制，显式校验租户归属
            batch = await s.scalar(
                select(ErpFulfillmentBatch)
                .where(ErpFulfillmentBatch.id == batch_id)
                .with_for_update())
            if not batch or batch.tenant_id != tid:
                raise HTTPException(404, "batch not found")
            items = (await s.scalars(select(ErpFulfillmentItem)
                     .where(ErpFulfillmentItem.batch_id == batch_id,
                            ErpFulfillmentItem.status.in_(
                                ["pending", "printed"]))
                     .with_for_update())).all()
            if not items:
                raise HTTPException(400, "no pending items")
            now = _now()
            wid = await _default_warehouse(s, tid)
            orders = {o.id: o for o in (await s.scalars(
                select(Order).where(Order.id.in_(
                    [i.order_id for i in items]))
                .with_for_update())).all()}
            # 必须锁行：本次要按 shipped_qty 判断「还剩几件没发」并累加它。
            # 不锁的话两次并发发货会各自读到同一个旧值，双方都认为还有货可发，
            # 于是同一批货被发两遍、库存也被扣两遍。
            order_items: dict[str, list] = {}
            for oi in (await s.scalars(select(OrderItem).where(
                    OrderItem.order_id.in_([i.order_id for i in items]))
                    .with_for_update())).all():
                order_items.setdefault(oi.order_id, []).append(oi)
            # 局部导入：shop_order 侧已经 import 了 shop_erp.events，
            # 顶层互引会成环
            from MAPstore.services.shop_order import order_statemachine as osm
            skipped: list[str] = []
            # 按订单分组：B2-4 起一个订单在批次里可能有多条行级拣配记录，
            # 逐条循环会给同一订单发出多条运单。一次发货动作＝一个包裹。
            fitems_by_order: dict[str, list] = {}
            for i in items:
                fitems_by_order.setdefault(i.order_id, []).append(i)
            for order_id, fitems in fitems_by_order.items():
                o = orders.get(order_id)
                if not o:
                    continue
                parcel = body.tracking.get(o.id) or ShipParcelIn()
                item_carrier = (fitems[0].carrier or parcel.carrier
                                or batch.carrier)
                lines = order_items.get(o.id, [])
                # 计划来源优先级：请求体 > 批次登记的行 > 剩余全部。
                # 批次登记的意图排在请求体之后，是因为实际装箱时可能临时改变
                # （缺货、拆箱），以现场为准；但请求体没说时必须按拣货单来，
                # 否则会把没打算发的货一并发出去。
                if not parcel.items:
                    spec = [ShipLineIn(order_item_id=f.order_item_id,
                                       qty=int(f.qty or 0))
                            for f in fitems
                            if f.order_item_id and int(f.qty or 0) > 0]
                    if spec:
                        parcel = parcel.model_copy(update={"items": spec})
                try:
                    plan = _shipping_plan(lines, parcel)
                except ValueError as e:
                    # 超发是**请求错误**而不是并发冲突，跳过并记原因；整批失败
                    # 会连累同批其他好单。
                    log.warning("skip order %s in batch %s: %s",
                                o.order_no, batch_id, e)
                    skipped.append(o.order_no)
                    continue
                if not plan:
                    log.info("order %s already fully shipped, skip", o.order_no)
                    skipped.append(o.order_no)
                    continue

                # 每次发货动作**新建**一条运单，不再覆写既有那条。覆写是 B2 之前
                # 的老毛病：第二个包裹一发，上一个包裹的运单号就此消失，买家再也
                # 查不到它的轨迹。
                ship = Shipment(tenant_id=o.tenant_id, order_id=o.id,
                                carrier=item_carrier,
                                tracking_no=parcel.tracking_no,
                                shipped_at=now)
                s.add(ship)
                await s.flush()

                # 批次创建时校验过订单是 paid，但**创建到实际发货之间订单可能
                # 已被取消或退款**。此前这里没有任何状态守卫，照样覆写成
                # shipped，于是已退款的订单被发货出库——货和钱两头空。
                # 跳过而不是整批失败：一笔坏单不该阻断同批其余订单；但跳过时
                # 必须连库存扣减一起跳过（continue 落在 atomic_adjust_stock 前）。
                #
                # 目标状态由行级量**派生**，不再一律写死 shipped：只发了一部分
                # 就该是 partially_shipped，否则买家看到「已发货」却收不到全部
                # 货，客服也查不出还剩什么没发。
                for line, qty in plan:
                    line.shipped_qty = int(line.shipped_qty or 0) + qty
                target = osm.derive_status(o, lines)
                try:
                    await osm.transition(s, o, target,
                                         reason=f"batch {batch_id}",
                                         extra={"updated_at": now})
                except (osm.InvalidOrderTransition,
                        osm.StaleOrderTransition) as e:
                    log.warning("skip shipping order %s in batch %s: %s",
                                o.order_no, batch_id, e)
                    skipped.append(o.order_no)
                    # 状态没推进，本次发货整体作废：回滚行级累加，别让
                    # shipped_qty 记上一笔并没有真正发出去的货。
                    for line, qty in plan:
                        line.shipped_qty = int(line.shipped_qty or 0) - qty
                    await s.delete(ship)
                    continue

                for line, qty in plan:
                    s.add(ShipmentItem(tenant_id=o.tenant_id,
                                       shipment_id=ship.id,
                                       order_item_id=line.id, qty=qty))
                for f in fitems:
                    f.status = "shipped"
                    f.tracking_no = parcel.tracking_no
                    f.shipped_at = now
                # 库存只扣**本次实发**的量。按整单扣的话，部分发货第一次就把
                # 剩余的货一起扣光，后面真发时库存已经不够。
                for line, qty in plan:
                    await atomic_adjust_stock(
                        s, tid, wid, line.product_id, line.variant_id, -qty,
                        "fulfill_out", "打单发货", ref_id=o.order_no,
                        by=auth.user_id)
            batch.status = "shipped" if all(
                x.status == "shipped" for x in items) else "partial"
            batch.updated_at = now
            result_status = batch.status
            shipped_count = len(items) - len(skipped)
            record_audit(
                s, auth, action="fulfillment_batch.shipped",
                entity_type="fulfillment_batch", entity_id=batch_id,
                after={"status": result_status, "shipped": shipped_count,
                       "skipped": skipped, "warehouse_id": wid})
            await s.commit()
        except InsufficientStockError as e:
            await s.rollback()
            await enqueue_event(
                db, tenant_id=tid, event_type="fulfillment.failed",
                idempotency_key=f"fulfillment:{batch_id}:failed",
                aggregate_type="fulfillment_batch", aggregate_id=batch_id,
                payload={"batch_id": batch_id, "error": str(e),
                         "reason": "insufficient_stock"})
            record_audit(db, auth, action="fulfillment_batch.failed",
                         entity_type="fulfillment_batch", entity_id=batch_id,
                         after={"error": str(e), "reason": "insufficient_stock"})
            await db.commit()
            raise HTTPException(409, str(e))
    # skipped 必须透出：批次里有订单因为已退款/已取消而没发，前端要能显示出来，
    # 否则商家以为整批都发了，实际有单没动。
    return {"ok": True, "status": result_status, "shipped": shipped_count,
            "skipped": skipped}


# ============================================================
# 9. 数据统计（Agent 问数，失败降级）
# ============================================================
@router.get("/events")
async def list_erp_events(status: str | None = Query(None),
                          page: int = Query(1, ge=1),
                          page_size: int = Query(50, ge=1, le=200),
                          auth: AuthContext = Depends(get_auth),
                          db=Depends(get_db_erp)):
    q = select(ErpOutboxEvent).where(
        ErpOutboxEvent.tenant_id == auth.tenant_id)
    if status:
        q = q.where(ErpOutboxEvent.status == status)
    total = await db.scalar(select(func.count()).select_from(q.subquery()))
    rows = (await db.scalars(q.order_by(ErpOutboxEvent.created_at.desc())
                             .offset((page - 1) * page_size)
                             .limit(page_size))).all()
    return {"total": total, "page": page, "page_size": page_size,
            "events": [{
                "id": e.id, "type": e.event_type,
                "aggregate_type": e.aggregate_type,
                "aggregate_id": e.aggregate_id, "status": e.status,
                "attempts": e.attempts, "max_attempts": e.max_attempts,
                "last_error": e.last_error,
                "published_at": (e.published_at.isoformat()
                                  if e.published_at else None),
                "created_at": e.created_at.isoformat()} for e in rows]}


@router.get("/audit")
async def list_erp_audit(action: str | None = Query(None),
                         page: int = Query(1, ge=1),
                         page_size: int = Query(50, ge=1, le=200),
                         auth: AuthContext = Depends(_erp_admin),
                         db=Depends(get_db_erp)):
    q = select(ErpAuditEvent).where(
        ErpAuditEvent.tenant_id == auth.tenant_id)
    if action:
        q = q.where(ErpAuditEvent.action == action)
    total = await db.scalar(select(func.count()).select_from(q.subquery()))
    rows = (await db.scalars(q.order_by(ErpAuditEvent.created_at.desc())
                             .offset((page - 1) * page_size)
                             .limit(page_size))).all()
    return {"total": total, "page": page, "page_size": page_size,
            "events": [{
                "id": e.id, "actor_id": e.actor_id, "action": e.action,
                "entity_type": e.entity_type, "entity_id": e.entity_id,
                "before": e.before_json, "after": e.after_json,
                "metadata": e.metadata_json,
                "created_at": e.created_at.isoformat()} for e in rows]}


@router.get("/ops/health")
async def ops_health(auth: AuthContext = Depends(get_auth), db=Depends(get_db_erp)):
    """租户级 ERP 运行健康快照，供 Dashboard 和告警采集。"""
    tid = auth.tenant_id
    now = _now()
    checks = {
        "outbox_failed": await db.scalar(select(func.count()).select_from(
            ErpOutboxEvent).where(ErpOutboxEvent.tenant_id == tid,
                                  ErpOutboxEvent.status == "failed")),
        # 死信必须单独计数并计入 critical（B8-6）。重试耗尽的行从 "failed"
        # 改成 "dead" 之后，这里不跟着加一项，outbox_failed 就会归零、健康
        # 检查反而变绿——事件永久丢失的那一刻，告警恰好熄灭。
        "outbox_dead": await db.scalar(select(func.count()).select_from(
            ErpOutboxEvent).where(ErpOutboxEvent.tenant_id == tid,
                                  ErpOutboxEvent.status == "dead")),
        "outbox_pending": await db.scalar(select(func.count()).select_from(
            ErpOutboxEvent).where(ErpOutboxEvent.tenant_id == tid,
                                  ErpOutboxEvent.status.in_(
                                      ["pending", "processing"]))),
        "pending_approvals": await db.scalar(
            select(func.count()).select_from(ErpAgentApproval).where(
                ErpAgentApproval.tenant_id == tid,
                ErpAgentApproval.status == "pending")),
        "overdue_purchase_orders": await db.scalar(
            select(func.count()).select_from(ErpPurchaseOrder).where(
                ErpPurchaseOrder.tenant_id == tid,
                ErpPurchaseOrder.status.in_(["issued", "partial"]),
                ErpPurchaseOrder.expected_at.is_not(None),
                ErpPurchaseOrder.expected_at < now)),
        "follow_ups_awaiting_connector": await db.scalar(
            select(func.count()).select_from(ErpSupplierFollowUpTask).where(
                ErpSupplierFollowUpTask.tenant_id == tid,
                ErpSupplierFollowUpTask.status == "awaiting_connector")),
        "follow_ups_failed": await db.scalar(select(func.count()).select_from(
            ErpSupplierFollowUpTask).where(
                ErpSupplierFollowUpTask.tenant_id == tid,
                ErpSupplierFollowUpTask.status == "failed")),
        "shipments_unpolled": await db.scalar(
            select(func.count()).select_from(ErpPurchaseShipment).where(
                ErpPurchaseShipment.tenant_id == tid,
                ErpPurchaseShipment.status == "in_transit",
                or_(ErpPurchaseShipment.last_polled_at.is_(None),
                    ErpPurchaseShipment.last_polled_at < now - timedelta(hours=2)))),
    }
    checks = {key: int(value or 0) for key, value in checks.items()}
    critical = (checks["outbox_failed"] or
                checks["outbox_dead"] or
                checks["overdue_purchase_orders"] or
                checks["follow_ups_awaiting_connector"] or
                checks["follow_ups_failed"])
    warning = checks["outbox_pending"] or checks["pending_approvals"] or checks[
        "shipments_unpolled"]
    status = "critical" if critical else "warn" if warning else "green"
    return {"tenant_id": tid, "status": status, "checks": checks,
            "generated_at": now.isoformat()}





async def _commerce_overview_legacy(auth: AuthContext = Depends(get_auth),
                                    db=Depends(get_db_erp)):
    """自有商店渠道总览：商品、库存、订单和异常统一聚合。

    商品归商户租户，订单归买家租户，因此订单统计必须使用 service
    会话并通过订单行上的商品归属筛选，不能误用 Order.tenant_id。
    """
    tid = auth.tenant_id
    product_stats = (await db.execute(select(
        func.count(Product.id),
        func.coalesce(func.sum(Product.stock), 0),
        func.coalesce(func.sum(Product.reserved_stock), 0),
    ).where(Product.tenant_id == tid, Product.active.is_(True)))).one()
    low_stock = await db.scalar(select(func.count(Product.id)).where(
        Product.tenant_id == tid, Product.active.is_(True),
        Product.stock <= Product.safety_stock))
    listing_failed = await db.scalar(select(func.count()).select_from(
        ErpListingTask).where(ErpListingTask.tenant_id == tid,
                              ErpListingTask.status == "failed"))
    collection_failed = await db.scalar(select(func.count()).select_from(
        ErpCollectionTask).where(ErpCollectionTask.tenant_id == tid,
                                 ErpCollectionTask.status == "failed"))
    async with session_factory() as s:
        order_rows = (await s.execute(
            select(Order.status, func.count(func.distinct(Order.id)))
            .join(OrderItem, OrderItem.order_id == Order.id)
            .join(Product, Product.id == OrderItem.product_id)
            .where(Product.tenant_id == tid, Order.is_test.is_(False))
            .group_by(Order.status))).all()
        last_order_at = await s.scalar(select(func.max(Order.created_at))
            .join(OrderItem, OrderItem.order_id == Order.id)
            .join(Product, Product.id == OrderItem.product_id)
            .where(Product.tenant_id == tid, Order.is_test.is_(False)))
    statuses = {status: int(count) for status, count in order_rows}
    return {
        "channel": "own_store",
        "channel_state": "connected",
        "products": {"active": int(product_stats[0] or 0)},
        "inventory": {
            "available": int(product_stats[1] or 0),
            "reserved": int(product_stats[2] or 0),
            "low_stock": int(low_stock or 0),
        },
        "orders": {
            "by_status": statuses,
            "awaiting_payment": statuses.get("pending_payment", 0),
            "awaiting_fulfillment": statuses.get("paid", 0),
            "in_transit": statuses.get("shipped", 0),
            "completed": statuses.get("delivered", 0),
        },
        "exceptions": {
            "failed_listing": int(listing_failed or 0),
            "failed_collection": int(collection_failed or 0),
        },
        "last_order_at": last_order_at.isoformat() if last_order_at else None,
    }


@router.get("/commerce/overview")
async def commerce_overview(auth: AuthContext = Depends(get_auth),
                            db=Depends(get_db_erp)):
    return await _run_endpoint_data_api(
        "commerce_overview", auth, db, _commerce_overview_legacy,
        dimensions=("tenant", "env", "day"),
        shaper=lambda value: shape_endpoint_response("commerce_overview", value))


class AnalyticsTrackIn(BaseModel):
    event: str = Field(min_length=1, max_length=32)
    session_id: str = Field(default="", max_length=64)
    path: str = Field(default="", max_length=255)
    meta: dict = Field(default_factory=dict)


# ERP 商家操作埋点白名单：看板只聚合这些已知事件，避免任意字符串污染
ERP_ANALYTICS_EVENTS = frozenset({
    "page_view", "login", "logout", "ship", "purchase", "ticket",
})


@router.post("/analytics/track", status_code=204)
async def analytics_track(body: AnalyticsTrackIn,
                          auth: AuthContext = Depends(get_auth)):
    """ERP 商家操作埋点（登录后）。

    写入统一 analytics_events（source=erp）；上报失败由前端静默降级。
    """
    if body.event not in ERP_ANALYTICS_EVENTS:
        raise HTTPException(400, f"unknown event: {body.event}")
    meta = body.meta if isinstance(body.meta, dict) else {}
    if len(meta) > 20:
        raise HTTPException(400, "meta too large")
    async with session_for(ORDER) as s:
        s.add(AnalyticsEvent(
            tenant_id=auth.tenant_id,
            source="erp",
            event=body.event,
            actor=auth.user_id,
            session_id=(body.session_id or "")[:64],
            path=(body.path or "")[:255],
            meta=meta,
        ))
        await s.commit()
    return Response(status_code=204)


async def _stats_overview_product_rows(db, tid: str, since: datetime):
    """(product_id, sold_qty, gmv_cents) 三元组列表——stats_overview 用来算
    sold_30d/gmv_cents/top_products 排序基数。

    3A6-3：``ANALYTICS_VIA_DORIS_ENABLED`` 开且 Doris 查询成功时走
    ``app.analytics.service``（走 Doris ``dwd_order_item_detail``）；旗标关
    或 Doris 查询抛异常（不可达/查询失败）都回落本函数下半段的 PG 直查
    ——原实现原样保留，不是"Doris 不行就返回空"，降级后用户看到的仍是
    正确数字，只是取数路径换回旧的。product/cost/pending_listing_tasks
    这几块**不**跟着搬（见 stats_overview 调用处注释），只有这个聚合
    子查询迁移。
    """
    if _analytics_data_api_enabled():
        try:
            # 3I3：端点只调用统一 Data API；Metric Registry 通过 metric
            # name 决定查询口径，租户/env/cache/rate-limit 在该入口收口。
            doris_rows = analytics_data_api.query(
                "sales_by_product", tenant_id=tid, env="prod",
                since=since, status_in=osm.PAID_STATUSES,
                limit=100_000)
            return [(r["product_id"], int(r["total_qty"] or 0),
                    int(r["total_gmv_cents"] or 0)) for r in doris_rows]
        except Exception:  # noqa: BLE001
            if not _analytics_pg_fallback_enabled():
                raise
            log.warning("stats_overview: Doris query failed, falling back "
                       "to PG direct query", exc_info=True)
    return (await db.execute(
        select(OrderItem.product_id, func.sum(OrderItem.qty),
               func.sum(OrderItem.qty * OrderItem.unit_price_cents))
        .join(Order, Order.id == OrderItem.order_id)
        .where(OrderItem.tenant_id == tid,
               Order.created_at >= since,
               Order.status.in_(list(osm.PAID_STATUSES)))
        .group_by(OrderItem.product_id))).all()


@router.get("/stats/overview")
async def stats_overview(auth: AuthContext = Depends(get_auth),
                         db=Depends(get_db_erp)):
    """商户 30 日销售总览：销量/GMV/毛利/待刊登任务数/热销榜。

    3A6-3：销量/GMV 聚合（``_stats_overview_product_rows``）第一批切到
    Doris 查询服务层，flag ``ANALYTICS_VIA_DORIS_ENABLED`` 控制、默认关。
    商品主档（Product）、采购成本（ErpProductExtra）、待刊登任务计数
    （ErpListingTask）三块**保持直查 PG**——它们在 Doris 侧没有对应 ODS
    表（3A7-1 六域表不含商品扩展属性/刊登任务；见
    backend/analytics/ddl/003_ods_tables.sql），且都是按租户键值直读的小
    表/计数，不是这个端点真正的分析负载，本来就不该为了"全迁"而新建一条
    没有数据源的 Doris 管道。
    """
    tid = auth.tenant_id
    cache_key = f"erp:stats:overview:{tid}"
    cached = await _cache_get_json(cache_key)
    if cached is not None:
        return cached
    since = _now() - timedelta(days=30)
    rows = await _stats_overview_product_rows(db, tid, since)
    sold_map = {pid: (q, g) for pid, q, g in rows}
    prods = (await db.scalars(select(Product).where(
        Product.tenant_id == tid))).all()
    extras = {e.product_id: e for e in
              (await db.scalars(select(ErpProductExtra).where(
                  ErpProductExtra.tenant_id == tid))).all()}
    profit = 0
    top = []
    for p in prods:
        q, gmv = sold_map.get(p.id, (0, 0))
        e = extras.get(p.id)
        cost = (e.purchase_price_cents if e else 0) * q
        profit += gmv - cost
        top.append({"product_id": p.id, "name": p.name, "sold": int(q),
                    "gmv_cents": int(gmv), "profit_cents": int(gmv - cost)})
    top.sort(key=lambda x: x["gmv_cents"], reverse=True)
    pending = await db.scalar(select(func.count()).select_from(
        ErpListingTask).where(ErpListingTask.tenant_id == tid,
                              ErpListingTask.status == "pending"))
    result = {"sold_30d": int(sum(x[1] for x in rows)),
              "gmv_cents": int(sum(x[2] for x in rows)),
              "profit_cents": int(profit),
              "pending_listing_tasks": int(pending or 0),
              "top_products": top[:10]}
    await _cache_set_json(cache_key, result)
    return result


async def _stats_trend_daily_agg(db, tid: str, since: datetime) -> dict:
    """{date_str: (qty, gmv_cents)}——stats_trend 按日聚合基数。

    3A6-3 治 C-5：原实现另开一个 ``session_factory()`` 服务级会话
    （``app.is_service='true'``，旁路 RLS）去读 Order/OrderItem/Product 再
    手工按 ``Product.tenant_id`` 过滤——"过滤逻辑分散在调用方"的旁路模式，
    是 app/analytics/service.py 模块 docstring 点名要治的先例。现在：

    - Doris 分支（``ANALYTICS_VIA_DORIS_ENABLED`` 开且查询成功）：走
      ``app.analytics.service.stats_trend_daily()`` → ``run_query()`` 的
      强制谓词入口，tenant_id 由服务层拼死，端点层碰不到 WHERE 拼接。
    - PG 回落分支（旗标关，或 Doris 查询异常）：复用请求本身注入的
      ``db``（``Depends(get_db_erp)``，与本文件其余端点同一条纪律），不再
      另开旁路会话——过滤仍显式写 ``Product.tenant_id == tid``，但读写的
      是同一个会话，不存在"用一个能看全租户的会话去手工挑"的旁路形状。
    """
    if _analytics_data_api_enabled():
        try:
            doris_rows = analytics_data_api.query(
                "sales_trend", tenant_id=tid, env="prod", since=since,
                status_in=osm.PAID_STATUSES, limit=90)
            return {str(r["dt"]): (int(r["total_qty"] or 0),
                                   int(r["total_gmv_cents"] or 0))
                   for r in doris_rows}
        except Exception:  # noqa: BLE001
            if not _analytics_pg_fallback_enabled():
                raise
            log.warning("stats_trend: Doris query failed, falling back "
                       "to PG direct query", exc_info=True)
    rows = (await db.execute(
        select(func.date(Order.created_at), func.sum(OrderItem.qty),
               func.sum(OrderItem.qty * OrderItem.unit_price_cents))
        .join(OrderItem, OrderItem.order_id == Order.id)
        .join(Product, Product.id == OrderItem.product_id)
        .where(Product.tenant_id == tid,
               Order.created_at >= since,
               Order.is_test.is_(False),
               Order.status.in_(list(osm.PAID_STATUSES)))
        .group_by(func.date(Order.created_at)))).all()
    return {str(d): (int(q or 0), int(g or 0)) for d, q, g in rows}


@router.get("/stats/trend")
async def stats_trend(days: int = Query(7, ge=3, le=90),
                      auth: AuthContext = Depends(get_auth),
                      db=Depends(get_db_erp)):
    """近 N 日销售趋势（本商户店铺订单，按日聚合销量/GMV）。

    3A6-3：聚合逻辑搬进 ``_stats_trend_daily_agg``（治 C-5，见其文档字符
    串）——本函数只负责缓存与按日期序列补零，不再直接碰 DB 会话。
    """
    tid = auth.tenant_id
    cache_key = f"erp:stats:trend:{tid}:{days}"
    cached = await _cache_get_json(cache_key)
    if cached is not None:
        return cached
    since = _now() - timedelta(days=days - 1)
    agg = await _stats_trend_daily_agg(db, tid, since)
    out = []
    for i in range(days - 1, -1, -1):
        day = (_now() - timedelta(days=i)).date()
        q, g = agg.get(str(day), (0, 0))
        out.append({"date": day.strftime("%m-%d"), "orders": q,
                    "gmv_cents": g})
    result = {"trend": out}
    await _cache_set_json(cache_key, result)
    return result


class AskIn(BaseModel):
    question: str


@router.post("/stats/ask")
async def stats_ask(body: AskIn, auth: AuthContext = Depends(get_auth),
                    db=Depends(get_db_erp)):
    """自然语言问数：先解析为 Registry 指标，再让 Agent 组织答案。

    迁移期间 ``ANALYTICS_VIA_DORIS_ENABLED`` 关闭时保留旧 PG 回落，打开时
    只经 Data API 取销售指标；LLM 永远只接收已按租户/env 隔离后的摘要，
    不再自行读取 PG 聚合文本。
    """
    tid = auth.tenant_id
    since = _now() - timedelta(days=30)
    # The model receives an approved Registry identity and bounded parameters;
    # it never receives a SQL string to invent/execute.
    metric_query = {
        "metric": "sales_by_product", "version": 1,
        "tenant_id": tid, "env": "prod",
        "window_days": 30, "dimensions": ["product"],
    }
    if _analytics_data_api_enabled():
        try:
            rows = analytics_data_api.query(
                "sales_by_product", tenant_id=tid, env="prod", since=since,
                status_in=osm.PAID_STATUSES, limit=20)
            data = "\n".join(
                f"{r.get('product_id')}: qty={r.get('total_qty')}, "
                f"gmv_cents={r.get('total_gmv_cents')}" for r in rows
            ) or "(no sales)"
        except Exception:  # noqa: BLE001
            if not _analytics_pg_fallback_enabled():
                raise
            log.warning("stats/ask: Data API query failed, falling back to PG",
                        exc_info=True)
            rows = (await db.execute(
                select(OrderItem.product_name, func.sum(OrderItem.qty),
                       func.sum(OrderItem.qty * OrderItem.unit_price_cents))
                .join(Order, Order.id == OrderItem.order_id)
                .where(OrderItem.tenant_id == tid,
                       Order.created_at >= since,
                       Order.status.in_(list(osm.PAID_STATUSES)))
                .group_by(OrderItem.product_name)
                .order_by(func.sum(OrderItem.qty).desc()).limit(20))).all()
            data = "\n".join(f"{n}: qty={q}, gmv_cents={g}" for n, q, g in rows) \
                or "(no sales)"
    else:
        rows = (await db.execute(
            select(OrderItem.product_name, func.sum(OrderItem.qty),
                   func.sum(OrderItem.qty * OrderItem.unit_price_cents))
            .join(Order, Order.id == OrderItem.order_id)
            .where(OrderItem.tenant_id == tid,
                   Order.created_at >= since,
                   Order.status.in_(list(osm.PAID_STATUSES)))
            .group_by(OrderItem.product_name)
            .order_by(func.sum(OrderItem.qty).desc()).limit(20))).all()
        data = "\n".join(f"{n}: qty={q}, gmv_cents={g}" for n, q, g in rows) \
            or "(no sales)"
    result = await erp_ai.analyze_sales(
        tid, db, body.question, data, metric_query=metric_query)
    if not result:
        result = {"answer": "数据已准备好。可尝试问:近 30 日哪个商品销量最高?",
                  "insights": ["Agent 不可用,已降级"]}
    return {"question": body.question, **result}


async def _analytics_overview_erp_agg(db, tid: str, since: datetime) -> dict:
    """ERP 段（商家自己的使用行为）聚合原始数据——PG/Doris 两条实现都产出
    同一个中间形状（``events``/``top_pages``/``pv_by_day`` 是
    ``[{"event"/"path"/"dt": ..., "cnt": ...}, ...]`` 的行列表，不是最终
    响应形状），下游 ``_analytics_overview_shape`` 只认这一份统一格式、不
    关心数据来自哪条分支——避免"Doris 路径和 PG 路径各自整形，两边悄悄长
    出不同的空值/排序处理"这种最容易漏测的分叉。

    3A6-4（3A 收尾清单第②项）：Doris 分支走
    ``app.analytics.service.analytics_overview_erp()``（``ods_analytics_
    events``，ddl/008_ods_analytics_events.sql）；旗标关或 Doris 查询异常
    都回落本函数下半段的 PG 直查——与 stats_overview/stats_trend 同一降级
    哲学，不返回空数据。
    """
    if _analytics_data_api_enabled():
        try:
            return analytics_data_api.query(
                "analytics_overview_erp", tenant_id=tid, env="prod",
                since=since, limit=1000)
        except Exception:  # noqa: BLE001
            if not _analytics_pg_fallback_enabled():
                raise
            log.warning("analytics_overview: ERP-segment Doris query "
                       "failed, falling back to PG direct query",
                       exc_info=True)
    erp_where = (AnalyticsEvent.source == "erp",
                 AnalyticsEvent.tenant_id == tid,
                 AnalyticsEvent.created_at >= since)
    page_views = await db.scalar(select(func.count()).select_from(
        AnalyticsEvent).where(*erp_where,
                              AnalyticsEvent.event == "page_view"))
    active_users = await db.scalar(select(func.count(
        func.distinct(AnalyticsEvent.actor))).select_from(
        AnalyticsEvent).where(*erp_where))
    event_rows = (await db.execute(
        select(AnalyticsEvent.event, func.count()).where(*erp_where)
        .group_by(AnalyticsEvent.event))).all()
    top_page_rows = (await db.execute(
        select(AnalyticsEvent.path, func.count()).where(
            *erp_where, AnalyticsEvent.event == "page_view",
            AnalyticsEvent.path != "")
        .group_by(AnalyticsEvent.path)
        .order_by(func.count().desc()).limit(10))).all()
    pv_rows = (await db.execute(
        select(func.date(AnalyticsEvent.created_at), func.count())
        .where(*erp_where, AnalyticsEvent.event == "page_view")
        .group_by(func.date(AnalyticsEvent.created_at)))).all()
    return {
        "page_views": int(page_views or 0),
        "active_users": int(active_users or 0),
        "events": [{"event": e, "cnt": int(c or 0)} for e, c in event_rows],
        "top_pages": [{"path": p, "cnt": int(c or 0)}
                      for p, c in top_page_rows],
        "pv_by_day": [{"dt": d, "cnt": int(c or 0)} for d, c in pv_rows],
    }


async def _analytics_overview_buyer_agg(db, ptid: str,
                                        since: datetime) -> dict:
    """买家段（商城访客行为）聚合原始数据，返回形状同上。

    PG 分支**不筛 tenant_id**——原实现如此（买家段是"平台商城全量"口径，
    见本端点主体文档字符串），本次迁移的 PG 回落分支原样保留，不顺手加上
    过滤（即使加了在当前唯一埋点写入路径下是 no-op，见下方 Doris 分支注释
    ——但"加不加"这件事本身不该在一次迁移任务里悄悄改变 PG 分支的查询
    语义，那正是本仓最忌讳的"顺手改口径"）。

    Doris 分支必须传 tenant_id（``run_query()`` 的强制纪律），调用方
    （``analytics_overview`` 主体）传的是 ``platform_tenant_id()``——
    ``analytics_events`` 里 source='shopfront' 的行只有唯一一个写入点
    （``MAPstore/services/shop_order/api.py`` 埋点端点），写入时 tenant_id 恒等于
    平台自营租户 id，所以"筛 tenant_id=ptid"与原 PG 分支"不筛"在结果集合
    上完全等价，不是口径变化，是把"PG 端本就成立的隐含不变量"显式喂给一个
    要求非空 tenant_id 的入口。
    """
    if _analytics_data_api_enabled():
        try:
            return analytics_data_api.query(
                "analytics_overview_buyer", tenant_id=ptid, env="prod",
                since=since, limit=1000)
        except Exception:  # noqa: BLE001
            if not _analytics_pg_fallback_enabled():
                raise
            log.warning("analytics_overview: buyer-segment Doris query "
                       "failed, falling back to PG direct query",
                       exc_info=True)
    buyer_where = (AnalyticsEvent.source == "shopfront",
                   AnalyticsEvent.created_at >= since)
    page_views = await db.scalar(select(func.count()).select_from(
        AnalyticsEvent).where(*buyer_where,
                              AnalyticsEvent.event == "page_view"))
    searches = await db.scalar(select(func.count()).select_from(
        AnalyticsEvent).where(*buyer_where,
                              AnalyticsEvent.event == "search"))
    funnel_rows = (await db.execute(
        select(AnalyticsEvent.event, func.count()).where(*buyer_where)
        .group_by(AnalyticsEvent.event))).all()
    # 3A6-4 真机验证顺带挖到的既有缺陷（两层，都是本次真机验证才暴露的，
    # SQLite 测试环境下两层都不会报错）：
    # 第一层——GROUP BY 之前必须跟 SELECT 一样调 .as_string()：原实现
    # （迁移前）GROUP BY 用的是裸 ``AnalyticsEvent.meta["product_id"]``
    # （json 类型表达式，不是 ``.as_string()`` 之后的 text），真机 asyncpg
    # 驱动对着 PG 的 json 列（不是 jsonb）GROUP BY 直接抛
    # ``UndefinedFunctionError: could not identify an equality operator for
    # type json``——json 类型没有默认的相等/GROUP BY 算子（jsonb 才有）。
    # 第二层——SELECT 和 GROUP BY 各自新建一个
    # ``AnalyticsEvent.meta["product_id"].as_string()`` 表达式对象时，
    # asyncpg 的 extended protocol 会把 JSON path 字面量 'product_id' 编译
    # 成两个不同的 bind 参数占位符（``$1``/``$5``），PG 校验 GROUP BY 时按
    # "SELECT 列表达式必须逐一出现在 GROUP BY 里"逐节点比对，两个不同占位
    # 符即使值相同也判定不匹配，报
    # ``GroupingError: column "analytics_events.meta" must appear in the
    # GROUP BY clause``。修法是只构造一次表达式对象、SELECT/GROUP BY 复用
    # 同一个 Python 对象，编译期自然产出同一个 bind 参数。
    # 两层修法都只是"让这条查询能跑"，product_id/query 在写入时永远是字符
    # 串（见 MAPstore/services/shop_order/api.py 埋点端点），分组结果不因此改变，
    # 不是口径变化。
    product_id_expr = AnalyticsEvent.meta["product_id"].as_string()
    prod_rows = (await db.execute(
        select(product_id_expr, func.count())
        .where(*buyer_where, AnalyticsEvent.event == "product_view")
        .group_by(product_id_expr)
        .order_by(func.count().desc()).limit(10))).all()
    query_expr = AnalyticsEvent.meta["query"].as_string()
    search_rows = (await db.execute(
        select(query_expr, func.count())
        .where(*buyer_where, AnalyticsEvent.event == "search")
        .group_by(query_expr)
        .order_by(func.count().desc()).limit(10))).all()
    return {
        "page_views": int(page_views or 0),
        "searches": int(searches or 0),
        "funnel": [{"event": e, "cnt": int(c or 0)} for e, c in funnel_rows],
        "top_products": [{"product_id": pid, "cnt": int(c or 0)}
                         for pid, c in prod_rows],
        "top_searches": [{"query": q, "cnt": int(c or 0)}
                         for q, c in search_rows],
    }


def _analytics_overview_shape(days: int, erp_agg: dict,
                              buyer_agg: dict) -> dict:
    """把 ``_analytics_overview_erp_agg``/``_analytics_overview_buyer_agg``
    的中间行列表，整形成端点最终响应——这段整形逻辑（零值补全、TOP-10 空值
    过滤、按日期序列补零）只写一遍，PG/Doris 两条数据来源共用，是本次迁移
    唯一的"逻辑"所在（两个 agg 函数只负责取数）。"""
    erp_events = {name: 0 for name in ERP_ANALYTICS_EVENTS}
    for row in erp_agg["events"]:
        if row["event"] in erp_events:
            erp_events[row["event"]] = int(row["cnt"] or 0)

    pv_by_day = {str(row["dt"]): int(row["cnt"] or 0)
                for row in erp_agg["pv_by_day"]}
    pv_trend = []
    for i in range(days - 1, -1, -1):
        day = (_now() - timedelta(days=i)).date()
        pv_trend.append({"date": day.strftime("%m-%d"),
                         "count": pv_by_day.get(str(day), 0)})

    funnel_names = ("product_view", "add_to_cart", "begin_checkout",
                    "payment_success", "payment_fail")
    funnel = {name: 0 for name in funnel_names}
    for row in buyer_agg["funnel"]:
        if row["event"] in funnel:
            funnel[row["event"]] = int(row["cnt"] or 0)

    # 原 PG 实现在拿到 TOP 10 之后才用 ``if pid``/``if q`` 过滤空值——理论
    # 上可能让最终结果少于 10 条，这是既有行为，两条数据来源都原样保留。
    top_products = [{"product_id": row["product_id"],
                     "count": int(row["cnt"] or 0)}
                    for row in buyer_agg["top_products"] if row["product_id"]]
    top_searches = [{"query": row["query"], "count": int(row["cnt"] or 0)}
                    for row in buyer_agg["top_searches"] if row["query"]]

    return {
        "days": days,
        "erp": {
            "page_views": int(erp_agg["page_views"] or 0),
            "active_users": int(erp_agg["active_users"] or 0),
            "events": erp_events,
            "top_pages": [{"path": row["path"], "count": int(row["cnt"] or 0)}
                          for row in erp_agg["top_pages"]],
            "pv_trend": pv_trend,
        },
        "buyer": {
            "page_views": int(buyer_agg["page_views"] or 0),
            "searches": int(buyer_agg["searches"] or 0),
            "funnel": funnel,
            "top_products": top_products,
            "top_searches": top_searches,
        },
    }


@router.get("/analytics/overview")
async def analytics_overview(days: int = Query(7, ge=3, le=90),
                             auth: AuthContext = Depends(get_auth),
                             db=Depends(get_db_erp)):
    """统一数据分析看板：ERP 商家使用行为 + 商城买家行为。

    ERP 段按当前租户隔离；买家段为平台商城全量（当前平台自营单商家模式）。

    3A6-4（3A 收尾清单第②项，接续 3A6-3）：补上了 ``ods_analytics_events``
    （ddl/008_ods_analytics_events.sql）+ pg_sync job，本端点现在跟
    stats/overview、stats/trend 一样受 ``ANALYTICS_VIA_DORIS_ENABLED``
    控制——旗标关（默认）固定走 PG；开且 Doris 查询成功走
    ``app.analytics.service`` 的强制租户谓词入口；Doris 查询异常回落 PG，
    不返回空数据（同一降级哲学，见 ``_analytics_overview_erp_agg``/
    ``_analytics_overview_buyer_agg`` 文档字符串）。

    治 C-5：原实现开一个 ``session_for(ORDER)`` 服务级会话
    （``app.is_service='true'``，旁路 RLS）读 ``AnalyticsEvent`` 再手工按
    ``AnalyticsEvent.tenant_id`` 过滤——与 stats_trend 迁移前的旧实现同一
    旁路形状。现在改用请求本身注入的 ``db``（``Depends(get_db_erp)``，与
    本文件其余端点同一纪律），PG 分支不再开旁路会话。
    """
    tid = auth.tenant_id
    since = _now() - timedelta(days=days - 1)
    ptid = await platform_tenant_id(db)
    erp_agg = await _analytics_overview_erp_agg(db, tid, since)
    buyer_agg = await _analytics_overview_buyer_agg(db, ptid, since)
    return _analytics_overview_shape(days, erp_agg, buyer_agg)


# ============================================================
# 商城运营补充能力：订单、售后、优惠券（已有 ERP 商品/采购不重复实现）
# ============================================================
def _shop_order_stmt(tid: str):
    """当前租户的 shop 订单。JOIN 去重用子查询：整行 DISTINCT 会对 json
    address 求等值比较报错，DISTINCT ON 又受 ORDER BY 匹配约束。"""
    subq = (select(OrderItem.order_id)
            .join(Product, Product.id == OrderItem.product_id)
            .where(Product.tenant_id == tid)
            .distinct().scalar_subquery())
    return select(Order).where(Order.id.in_(subq),
                               Order.is_test.is_(False))


async def _shop_order_for_tenant(db, tid: str, order_id: str):
    return await db.scalar(_shop_order_stmt(tid).where(Order.id == order_id))


async def _shop_order_context(db, orders: list[Order]):
    ids = [o.id for o in orders]
    if not ids:
        return {}, {}, {}
    items = (await db.scalars(select(OrderItem).where(
        OrderItem.order_id.in_(ids)))).all()
    users = (await db.scalars(select(User).where(
        User.id.in_({o.user_id for o in orders if o.user_id})))).all()
    shipments = (await db.scalars(select(Shipment)
                                  .where(Shipment.order_id.in_(ids))
                                  .order_by(Shipment.shipped_at))).all()
    by_order: dict[str, list] = {}
    for item in items:
        by_order.setdefault(item.order_id, []).append(item)
    # 第三项是列表而非单条：原来的 {s.order_id: s} 在多运单下后一条会静默盖掉
    # 前一条（B2-1 起 order_id 不再唯一），列表页的运单号会随查询顺序漂移。
    ships_by_order: dict[str, list] = {}
    for s in shipments:
        ships_by_order.setdefault(s.order_id, []).append(s)
    return by_order, {u.id: u for u in users}, ships_by_order


def _shop_order_public(order: Order, items: list, buyer: User | None,
                       shipments: list | None = None) -> dict:
    return {
        "id": order.id,
        "order_no": order.order_no,
        "status": order.status,
        "is_guest": not order.user_id,
        "buyer_email": (buyer.email if buyer else "")
                       or (getattr(order, "guest_email", "") or ""),
        "subtotal_cents": order.subtotal_cents,
        "shipping_fee_cents": order.shipping_fee_cents,
        "discount_cents": order.discount_cents,
        "coupon_code": order.coupon_code,
        "tax_cents": getattr(order, "tax_cents", 0) or 0,
        "duty_cents": getattr(order, "duty_cents", 0) or 0,
        "total_cents": order.total_cents,
        "currency": order.currency,
        "address": order.address or {},
        "items": [{
            "id": item.id,
            "product_id": item.product_id,
            "product_name": item.product_name,
            "variant_id": item.variant_id,
            "variant_sku": item.variant_sku,
            "variant_label": item.variant_label,
            "unit_price_cents": item.unit_price_cents,
            "qty": item.qty,
        } for item in items],
        "shipments": [{"id": s.id, "carrier": s.carrier,
                       "tracking_no": s.tracking_no, "status": s.status}
                      for s in (shipments or [])],
        # 兼容字段：取**最近**一条，不是任取一条
        "shipment": None if not shipments else {
            "id": shipments[-1].id,
            "carrier": shipments[-1].carrier,
            "tracking_no": shipments[-1].tracking_no,
            "status": shipments[-1].status,
        },
        "paid_at": order.paid_at.isoformat() if order.paid_at else None,
        "created_at": order.created_at.isoformat(),
    }


@router.get("/shop/orders")
async def list_shop_orders(status: str = "", q: str = "",
                           auth: AuthContext = Depends(get_auth)):
    """当前租户店铺的全状态订单，不按买家租户泄露数据。"""
    stmt = _shop_order_stmt(auth.tenant_id)
    if status:
        stmt = stmt.where(Order.status == status)
    keyword = q.strip()
    if keyword:
        stmt = stmt.outerjoin(User, User.id == Order.user_id).where(or_(
            Order.order_no.ilike(f"%{keyword}%"),
            Order.guest_email.ilike(f"%{keyword}%"),
            User.email.ilike(f"%{keyword}%")))
    stmt = stmt.order_by(Order.created_at.desc()).limit(200)
    async with session_factory() as db:
        orders = (await db.scalars(stmt)).all()
        by_order, users, shipments = await _shop_order_context(db, orders)
        return {"orders": [_shop_order_public(
            order, by_order.get(order.id, []), users.get(order.user_id),
            shipments.get(order.id, [])) for order in orders]}


@router.get("/shop/orders/export.csv")
async def export_shop_orders(auth: AuthContext = Depends(get_auth)):
    import csv

    async with session_factory() as db:
        orders = (await db.scalars(_shop_order_stmt(auth.tenant_id)
                                   .order_by(Order.created_at.desc())
                                   .limit(10_000))).all()
        by_order, users, _ = await _shop_order_context(db, orders)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["订单号", "状态", "币种", "小计(元)", "运费(元)",
                     "折扣(元)", "总额(元)", "下单时间", "支付时间",
                     "商品清单", "买家邮箱", "收件人", "电话", "国家",
                     "详细地址"])
    for order in orders:
        address = order.address or {}
        writer.writerow([
            order.order_no, order.status, order.currency,
            f"{order.subtotal_cents / 100:.2f}",
            f"{order.shipping_fee_cents / 100:.2f}",
            f"{order.discount_cents / 100:.2f}",
            f"{order.total_cents / 100:.2f}",
            order.created_at.isoformat(),
            order.paid_at.isoformat() if order.paid_at else "",
            " | ".join(f"{item.product_name} x{item.qty}"
                       for item in by_order.get(order.id, [])),
            (users.get(order.user_id).email if users.get(order.user_id)
             else "") or getattr(order, "guest_email", ""),
            address.get("name", ""), address.get("phone", ""),
            address.get("country", ""),
            ", ".join(x for x in [address.get("line1"), address.get("line2"),
                                   address.get("city"), address.get("state"),
                                   address.get("zip")] if x),
        ])
    return Response(content="\ufeff" + buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition":
                             "attachment; filename=orders_export.csv"})


@router.get("/shop/orders/{order_id}")
async def shop_order_detail(order_id: str,
                            auth: AuthContext = Depends(get_auth)):
    async with session_factory() as db:
        order = await _shop_order_for_tenant(db, auth.tenant_id, order_id)
        if not order:
            raise HTTPException(404, "order not found")
        by_order, users, shipments = await _shop_order_context(db, [order])
        return {"order": _shop_order_public(
            order, by_order.get(order.id, []), users.get(order.user_id),
            shipments.get(order.id, []))}


@router.get("/shop/shipments/{shipment_id}/tracking")
async def shop_shipment_tracking(shipment_id: str,
                                 auth: AuthContext = Depends(get_auth)):
    async with session_factory() as db:
        shipment = await db.scalar(
            select(Shipment)
            .join(Order, Order.id == Shipment.order_id)
            .join(OrderItem, OrderItem.order_id == Order.id)
            .join(Product, Product.id == OrderItem.product_id)
            .where(Shipment.id == shipment_id,
                   Product.tenant_id == auth.tenant_id)
            .distinct(Shipment.id))
        if not shipment:
            raise HTTPException(404, "shipment not found")
        events = (await db.scalars(select(TrackingEvent).where(
            TrackingEvent.shipment_id == shipment.id)
            .order_by(TrackingEvent.occurred_at.desc()))).all()
        return {"carrier": shipment.carrier or "",
                "tracking_no": shipment.tracking_no or "",
                "status": shipment.status or "",
                "track17_registered": bool(shipment.track17_registered),
                "shipped_at": shipment.shipped_at.isoformat()
                if shipment.shipped_at else None,
                "delivered_at": shipment.delivered_at.isoformat()
                if shipment.delivered_at else None,
                "events": [{
                    "occurred_at": event.occurred_at.isoformat()
                    if event.occurred_at else None,
                    "location": event.location or "",
                    "description": event.description or "",
                } for event in events]}


class ShopOrderRefundIn(BaseModel):
    amount_cents: int | None = Field(None, ge=1)


@router.post("/shop/orders/{order_id}/refund")
async def refund_shop_order(order_id: str, req: ShopOrderRefundIn | None = None,
                            auth: AuthContext = Depends(_erp_operator)):
    from MAPstore.backend.platform_services.payment import PaymentError
    from app.api.routes_platform import _execute_order_refund

    async with session_factory() as db:
        order = await _shop_order_for_tenant(db, auth.tenant_id, order_id)
        if not order:
            raise HTTPException(404, "order not found")
        if order.status not in osm.REFUNDABLE_STATUSES:
            raise HTTPException(409,
                                f"order not refundable in status '{order.status}'")
        try:
            refund, restocked = await _execute_order_refund(
                db, order, (req.amount_cents or 0) if req else 0)
        except PaymentError as exc:
            raise HTTPException(502, f"refund failed: {exc}") from exc
        await db.commit()
        return {"ok": True, "status": order.status,
                "refund_id": refund.get("id", ""),
                "refunded_cents": order.refunded_cents,
                "restocked": restocked}


def _shop_refund_public(rr: RefundRequest, order: Order,
                        buyer: User | None) -> dict:
    amount = getattr(rr, "amount_cents", 0) or order.total_cents
    return {"id": rr.id, "order_id": rr.order_id,
            "order_no": order.order_no, "total_cents": order.total_cents,
            "amount_cents": amount, "currency": order.currency,
            "order_status": order.status,
            "buyer_email": (buyer.email if buyer else "")
                           or getattr(order, "guest_email", ""),
            "reason": rr.reason, "status": rr.status,
            "partial": bool(getattr(rr, "amount_cents", 0)
                             and rr.amount_cents < order.total_cents),
            "refund_id": rr.refund_id,
            "reviewed_at": rr.reviewed_at.isoformat()
            if rr.reviewed_at else None,
            "created_at": rr.created_at.isoformat()}


async def _shop_refund_for_tenant(db, tid: str, request_id: str):
    return await db.scalar(
        select(RefundRequest)
        .join(Order, Order.id == RefundRequest.order_id)
        .join(OrderItem, OrderItem.order_id == Order.id)
        .join(Product, Product.id == OrderItem.product_id)
        .where(RefundRequest.id == request_id, Product.tenant_id == tid)
        .distinct(RefundRequest.id))


@router.get("/shop/refund-requests")
async def list_shop_refund_requests(status: str = "",
                                    auth: AuthContext = Depends(get_auth)):
    subq = (select(OrderItem.order_id)
            .join(Product, Product.id == OrderItem.product_id)
            .where(Product.tenant_id == auth.tenant_id)
            .distinct().scalar_subquery())
    stmt = (select(RefundRequest)
            .where(RefundRequest.order_id.in_(subq))
            .order_by(RefundRequest.created_at.desc()).limit(200))
    if status:
        stmt = stmt.where(RefundRequest.status == status)
    async with session_factory() as db:
        rows = (await db.scalars(stmt)).all()
        orders = {o.id: o for o in (await db.scalars(select(Order).where(
            Order.id.in_({r.order_id for r in rows})))).all()} if rows else {}
        users = {u.id: u for u in (await db.scalars(select(User).where(
            User.id.in_({r.user_id for r in rows if r.user_id})))).all()} \
            if rows else {}
        return {"refund_requests": [_shop_refund_public(
            row, orders[row.order_id], users.get(row.user_id))
            for row in rows if row.order_id in orders]}


@router.post("/shop/refund-requests/{request_id}/approve")
async def approve_shop_refund(request_id: str,
                              auth: AuthContext = Depends(_erp_admin)):
    from MAPstore.backend.platform_services.shop_mail import notify_refund_result
    from MAPstore.backend.platform_services.payment import PaymentError
    from app.api.routes_platform import _execute_order_refund

    async with session_factory() as db:
        rr = await _shop_refund_for_tenant(db, auth.tenant_id, request_id)
        if not rr:
            raise HTTPException(404, "refund request not found")
        if rr.status != "pending":
            raise HTTPException(409, f"request already {rr.status}")
        order = await db.get(Order, rr.order_id)
        if not order or order.status not in osm.REFUNDABLE_STATUSES:
            raise HTTPException(409, "order not refundable")
        try:
            refund, _ = await _execute_order_refund(
                db, order, getattr(rr, "amount_cents", 0) or 0)
        except PaymentError as exc:
            raise HTTPException(502, f"refund failed: {exc}") from exc
        rr.status = "approved"
        rr.reviewed_by = auth.user_id
        rr.reviewed_at = _now()
        rr.refund_id = refund.get("id", "")
        await db.commit()
        await notify_refund_result(db, order, True)
        return {"ok": True, "status": rr.status, "refund_id": rr.refund_id}


@router.post("/shop/refund-requests/{request_id}/reject")
async def reject_shop_refund(request_id: str,
                             auth: AuthContext = Depends(_erp_admin)):
    from MAPstore.backend.platform_services.shop_mail import notify_refund_result

    async with session_factory() as db:
        rr = await _shop_refund_for_tenant(db, auth.tenant_id, request_id)
        if not rr:
            raise HTTPException(404, "refund request not found")
        if rr.status != "pending":
            raise HTTPException(409, f"request already {rr.status}")
        rr.status = "rejected"
        rr.reviewed_by = auth.user_id
        rr.reviewed_at = _now()
        await db.commit()
        order = await db.get(Order, rr.order_id)
        if order:
            await notify_refund_result(db, order, False)
        return {"ok": True, "status": rr.status}


class ShopCouponIn(BaseModel):
    code: str
    kind: str = "percent"
    value: int = 0
    min_subtotal_cents: int = 0
    max_uses: int = 0
    expires_at: str | None = None
    active: bool = True


def _shop_coupon_public(coupon: ShopCoupon) -> dict:
    return {"id": coupon.id, "code": coupon.code, "kind": coupon.kind,
            "value": coupon.value, "min_subtotal_cents": coupon.min_subtotal_cents,
            "max_uses": coupon.max_uses, "used_count": coupon.used_count,
            "expires_at": coupon.expires_at.isoformat()
            if coupon.expires_at else None, "active": coupon.active}


def _validate_shop_coupon(req: ShopCouponIn) -> str:
    code = req.code.strip().upper()
    if not code or len(code) > 64:
        raise HTTPException(422, "invalid coupon code")
    if req.kind not in ("percent", "fixed"):
        raise HTTPException(422, "kind must be percent or fixed")
    if req.kind == "percent" and not 1 <= req.value <= 100:
        raise HTTPException(422, "percent value must be 1-100")
    if req.kind == "fixed" and req.value <= 0:
        raise HTTPException(422, "fixed value must be positive cents")
    if req.min_subtotal_cents < 0 or req.max_uses < 0:
        raise HTTPException(422, "negative fields")
    return code


def _shop_coupon_expires(value: str | None):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(
            tzinfo=None)
    except ValueError as exc:
        raise HTTPException(422, "expires_at must be ISO format") from exc


@router.get("/shop/coupons")
async def list_shop_coupons(auth: AuthContext = Depends(get_auth),
                            db=Depends(get_db_erp)):
    rows = (await db.scalars(select(ShopCoupon).where(
        ShopCoupon.tenant_id == auth.tenant_id)
        .order_by(ShopCoupon.created_at.desc()).limit(200))).all()
    return {"coupons": [_shop_coupon_public(row) for row in rows]}


@router.post("/shop/coupons")
async def create_shop_coupon(req: ShopCouponIn,
                             auth: AuthContext = Depends(_erp_admin),
                             db=Depends(get_db_erp)):
    code = _validate_shop_coupon(req)
    if await db.scalar(select(ShopCoupon).where(
            ShopCoupon.tenant_id == auth.tenant_id,
            ShopCoupon.code == code)):
        raise HTTPException(409, f"coupon code exists: {code}")
    coupon = ShopCoupon(
        tenant_id=auth.tenant_id, code=code, kind=req.kind, value=req.value,
        min_subtotal_cents=req.min_subtotal_cents, max_uses=req.max_uses,
        active=req.active, expires_at=_shop_coupon_expires(req.expires_at))
    db.add(coupon)
    await db.commit()
    return _shop_coupon_public(coupon)


@router.put("/shop/coupons/{coupon_id}")
async def update_shop_coupon(coupon_id: str, req: ShopCouponIn,
                             auth: AuthContext = Depends(_erp_admin),
                             db=Depends(get_db_erp)):
    coupon = await db.scalar(select(ShopCoupon).where(
        ShopCoupon.id == coupon_id, ShopCoupon.tenant_id == auth.tenant_id))
    if not coupon:
        raise HTTPException(404, "coupon not found")
    code = _validate_shop_coupon(req)
    duplicate = await db.scalar(select(ShopCoupon).where(
        ShopCoupon.tenant_id == auth.tenant_id,
        ShopCoupon.code == code, ShopCoupon.id != coupon_id))
    if duplicate:
        raise HTTPException(409, f"coupon code exists: {code}")
    coupon.code = code
    coupon.kind = req.kind
    coupon.value = req.value
    coupon.min_subtotal_cents = req.min_subtotal_cents
    coupon.max_uses = req.max_uses
    coupon.active = req.active
    coupon.expires_at = _shop_coupon_expires(req.expires_at)
    await db.commit()
    return _shop_coupon_public(coupon)


@router.delete("/shop/coupons/{coupon_id}")
async def delete_shop_coupon(coupon_id: str,
                             auth: AuthContext = Depends(_erp_admin),
                             db=Depends(get_db_erp)):
    coupon = await db.scalar(select(ShopCoupon).where(
        ShopCoupon.id == coupon_id, ShopCoupon.tenant_id == auth.tenant_id))
    if not coupon:
        raise HTTPException(404, "coupon not found")
    await db.delete(coupon)
    await db.commit()
    return {"ok": True}


@router.get("/shop/coupons/{coupon_id}/usages")
async def shop_coupon_usages(coupon_id: str,
                             auth: AuthContext = Depends(get_auth),
                             db=Depends(get_db_erp)):
    coupon = await db.scalar(select(ShopCoupon).where(
        ShopCoupon.id == coupon_id, ShopCoupon.tenant_id == auth.tenant_id))
    if not coupon:
        raise HTTPException(404, "coupon not found")
    async with session_factory() as service_db:
        orders = (await service_db.scalars(
            _shop_order_stmt(auth.tenant_id)
            .where(Order.coupon_code == coupon.code)
            .order_by(Order.created_at.desc()).limit(200))).all()
        _, users, _ = await _shop_order_context(service_db, orders)
    return {"code": coupon.code, "usages": [{
        "order_no": order.order_no, "status": order.status,
        "discount_cents": order.discount_cents,
        "total_cents": order.total_cents, "currency": order.currency,
        "buyer_email": (users.get(order.user_id).email
                         if users.get(order.user_id) else "")
                       or getattr(order, "guest_email", ""),
        "created_at": order.created_at.isoformat(),
    } for order in orders if order.status != "cancelled"]}


# ============================================================
# 10. 网站管理（/v1/erp/website/*）：站点配置 / CMS 页面 /
#     多语言内容 / 渠道店铺 —— 面向买家前台的一站式网站运营
# ============================================================
_WEBSITE_LOCALES = ["en", "zh-TW", "ko", "ja", "vi", "ar"]
_WEBSITE_LOCALE_NAMES = {"en": "英语", "zh-TW": "繁体中文", "ko": "韩语",
                         "ja": "日语", "vi": "越南语", "ar": "阿拉伯语"}
_WEBSITE_CURRENCIES = ["USD", "EUR", "GBP", "HKD", "JPY", "KRW", "VND", "AED"]
_WEBSITE_PAGE_TYPES = {"home", "about", "terms", "help", "custom"}
_WEBSITE_STORE_CHANNELS = {"amazon", "temu", "shopify", "tiktok", "walmart",
                           "ebay", "aliexpress", "own_store"}
_I18N_FIELDS = {"title", "content", "seo_title", "seo_description", "name",
                "footer_text"}


class WebsiteSiteIn(BaseModel):
    code: str = ""
    name: str = ""
    domain: str = ""
    status: str = "draft"
    is_default: bool = False
    default_locale: str = "en"
    locales: list[str] = Field(default_factory=list)
    currencies: list[str] = Field(default_factory=list)
    timezone: str = "UTC"
    seo_title: str = ""
    seo_description: str = ""
    seo_keywords: str = ""
    logo_url: str = ""
    favicon_url: str = ""
    footer_text: str = ""
    nav_menus: dict = Field(default_factory=dict)
    banners: list[dict] = Field(default_factory=list)
    note: str = ""


class WebsitePageIn(BaseModel):
    site_id: str = ""
    slug: str = ""
    title: str = ""
    page_type: str = "custom"
    content: str = ""
    status: str = "draft"
    sort_order: int = 0
    seo_title: str = ""
    seo_description: str = ""


class WebsiteI18nIn(BaseModel):
    value: str = ""
    translated: bool = False
    auto_translated: bool = False


class WebsiteI18nGenerateIn(BaseModel):
    site_id: str = ""
    ref_type: str = "site"          # site / page
    ref_id: str = ""
    locales: list[str] = Field(default_factory=list)
    overwrite: bool = False


class ChannelStoreIn(BaseModel):
    channel: str = ""
    store_code: str = ""
    store_name: str = ""
    region: str = ""
    currency: str = "USD"
    status: str = "active"
    auth_status: str = "not_authorized"
    external_shop_id: str = ""
    website_site_id: str = ""
    note: str = ""


def _site_public(site: ErpWebsiteSite) -> dict:
    return {"id": site.id, "code": site.code, "name": site.name,
            "domain": site.domain, "status": site.status,
            "is_default": site.is_default,
            "default_locale": site.default_locale,
            "locales": site.locales or [], "currencies": site.currencies or [],
            "timezone": site.timezone, "seo_title": site.seo_title,
            "seo_description": site.seo_description,
            "seo_keywords": site.seo_keywords, "logo_url": site.logo_url,
            "favicon_url": site.favicon_url, "footer_text": site.footer_text,
            "nav_menus": site.nav_menus or {}, "banners": site.banners or [],
            "note": site.note,
            "created_at": site.created_at.isoformat(),
            "updated_at": site.updated_at.isoformat()}


def _page_public(page: ErpWebsitePage) -> dict:
    return {"id": page.id, "site_id": page.site_id, "slug": page.slug,
            "title": page.title, "page_type": page.page_type,
            "content": page.content, "status": page.status,
            "sort_order": page.sort_order, "seo_title": page.seo_title,
            "seo_description": page.seo_description,
            "published_at": (page.published_at.isoformat()
                             if page.published_at else None),
            "created_at": page.created_at.isoformat(),
            "updated_at": page.updated_at.isoformat()}


def _i18n_public(row: ErpWebsiteI18n) -> dict:
    return {"id": row.id, "site_id": row.site_id, "ref_type": row.ref_type,
            "ref_id": row.ref_id, "field": row.field, "locale": row.locale,
            "value": row.value, "translated": row.translated,
            "auto_translated": row.auto_translated,
            "updated_at": row.updated_at.isoformat()}


def _store_public(store: ErpChannelStore) -> dict:
    return {"id": store.id, "channel": store.channel,
            "store_code": store.store_code, "store_name": store.store_name,
            "region": store.region, "currency": store.currency,
            "status": store.status, "auth_status": store.auth_status,
            "external_shop_id": store.external_shop_id,
            "website_site_id": store.website_site_id,
            "last_sync_at": (store.last_sync_at.isoformat()
                             if store.last_sync_at else None),
            "last_error": store.last_error, "note": store.note,
            "created_at": store.created_at.isoformat(),
            "updated_at": store.updated_at.isoformat()}


async def _require_site(db, tid: str, site_id: str) -> ErpWebsiteSite:
    site = await db.scalar(select(ErpWebsiteSite).where(
        ErpWebsiteSite.tenant_id == tid, ErpWebsiteSite.id == site_id))
    if not site:
        raise HTTPException(404, "site not found")
    return site


async def _clear_other_defaults(db, tid: str, keep_id: str) -> None:
    rows = (await db.scalars(select(ErpWebsiteSite).where(
        ErpWebsiteSite.tenant_id == tid,
        ErpWebsiteSite.is_default.is_(True),
        ErpWebsiteSite.id != keep_id))).all()
    for row in rows:
        row.is_default = False


# ---- 站点配置 -------------------------------------------------
@router.get("/website/sites")
async def website_list_sites(auth: AuthContext = Depends(get_auth),
                             db=Depends(get_db_erp)):
    rows = (await db.scalars(select(ErpWebsiteSite).where(
        ErpWebsiteSite.tenant_id == auth.tenant_id)
        .order_by(ErpWebsiteSite.is_default.desc(),
                  ErpWebsiteSite.created_at))).all()
    return {"sites": [_site_public(r) for r in rows]}


@router.post("/website/sites")
async def website_create_site(body: WebsiteSiteIn,
                              auth: AuthContext = Depends(_erp_operator),
                              db=Depends(get_db_erp)):
    tid = auth.tenant_id
    code = body.code.strip().lower() or body.name.strip().lower()
    if not code:
        raise HTTPException(400, "code or name is required")
    existing = await db.scalar(select(ErpWebsiteSite).where(
        ErpWebsiteSite.tenant_id == tid, ErpWebsiteSite.code == code))
    if existing:
        raise HTTPException(409, "site code already exists")
    if body.default_locale not in _WEBSITE_LOCALES:
        raise HTTPException(400, f"unsupported locale: {body.default_locale}")
    locales = [loc for loc in body.locales
               if loc in _WEBSITE_LOCALES] or [body.default_locale]
    if body.default_locale not in locales:
        locales.insert(0, body.default_locale)
    if body.is_default:
        await _clear_other_defaults(db, tid, "__none__")
    site = ErpWebsiteSite(
        tenant_id=tid, code=code, name=body.name.strip() or code,
        domain=body.domain.strip(), status=body.status,
        is_default=body.is_default, default_locale=body.default_locale,
        locales=locales, currencies=body.currencies or ["USD"],
        timezone=body.timezone, seo_title=body.seo_title,
        seo_description=body.seo_description, seo_keywords=body.seo_keywords,
        logo_url=body.logo_url, favicon_url=body.favicon_url,
        footer_text=body.footer_text, nav_menus=body.nav_menus,
        banners=body.banners, note=body.note)
    db.add(site)
    await db.flush()
    record_audit(db, auth, action="website.site.created",
                 entity_type="website_site", entity_id=site.id,
                 after={"code": code, "name": site.name})
    await db.commit()
    return {"ok": True, "id": site.id}


@router.get("/website/sites/{site_id}")
async def website_get_site(site_id: str,
                           auth: AuthContext = Depends(get_auth),
                           db=Depends(get_db_erp)):
    site = await _require_site(db, auth.tenant_id, site_id)
    return {"site": _site_public(site)}


@router.put("/website/sites/{site_id}")
async def website_update_site(site_id: str, body: WebsiteSiteIn,
                              auth: AuthContext = Depends(_erp_operator),
                              db=Depends(get_db_erp)):
    tid = auth.tenant_id
    site = await _require_site(db, tid, site_id)
    code = body.code.strip().lower()
    if code and code != site.code:
        existing = await db.scalar(select(ErpWebsiteSite).where(
            ErpWebsiteSite.tenant_id == tid, ErpWebsiteSite.code == code))
        if existing:
            raise HTTPException(409, "site code already exists")
        site.code = code
    if body.default_locale not in _WEBSITE_LOCALES:
        raise HTTPException(400, f"unsupported locale: {body.default_locale}")
    site.name = body.name.strip() or site.name
    site.domain = body.domain.strip()
    site.status = body.status
    site.default_locale = body.default_locale
    site.locales = ([loc for loc in body.locales
                     if loc in _WEBSITE_LOCALES] or [body.default_locale])
    if body.default_locale not in site.locales:
        site.locales.insert(0, body.default_locale)
    site.currencies = body.currencies or ["USD"]
    site.timezone = body.timezone
    site.seo_title = body.seo_title
    site.seo_description = body.seo_description
    site.seo_keywords = body.seo_keywords
    site.logo_url = body.logo_url
    site.favicon_url = body.favicon_url
    site.footer_text = body.footer_text
    site.nav_menus = body.nav_menus
    site.banners = body.banners
    site.note = body.note
    if body.is_default and not site.is_default:
        await _clear_other_defaults(db, tid, site.id)
        site.is_default = True
    record_audit(db, auth, action="website.site.updated",
                 entity_type="website_site", entity_id=site.id,
                 after={"name": site.name, "status": site.status})
    await db.commit()
    return {"ok": True, "id": site.id}


@router.delete("/website/sites/{site_id}")
async def website_delete_site(site_id: str,
                              auth: AuthContext = Depends(_erp_operator),
                              db=Depends(get_db_erp)):
    tid = auth.tenant_id
    site = await _require_site(db, tid, site_id)
    pages = (await db.scalars(select(ErpWebsitePage).where(
        ErpWebsitePage.tenant_id == tid,
        ErpWebsitePage.site_id == site_id))).all()
    for page in pages:
        await db.delete(page)
    i18n_rows = (await db.scalars(select(ErpWebsiteI18n).where(
        ErpWebsiteI18n.tenant_id == tid,
        ErpWebsiteI18n.site_id == site_id))).all()
    for row in i18n_rows:
        await db.delete(row)
    record_audit(db, auth, action="website.site.deleted",
                 entity_type="website_site", entity_id=site_id,
                 after={"name": site.name})
    await db.delete(site)
    await db.commit()
    return {"ok": True}


# ---- CMS 页面 -------------------------------------------------
@router.get("/website/pages")
async def website_list_pages(site_id: str = "",
                             auth: AuthContext = Depends(get_auth),
                             db=Depends(get_db_erp)):
    stmt = select(ErpWebsitePage).where(
        ErpWebsitePage.tenant_id == auth.tenant_id)
    if site_id:
        stmt = stmt.where(ErpWebsitePage.site_id == site_id)
    rows = (await db.scalars(stmt.order_by(ErpWebsitePage.sort_order,
                                           ErpWebsitePage.created_at))).all()
    return {"pages": [_page_public(r) for r in rows]}


@router.post("/website/pages")
async def website_create_page(body: WebsitePageIn,
                              auth: AuthContext = Depends(_erp_operator),
                              db=Depends(get_db_erp)):
    tid = auth.tenant_id
    if not body.site_id:
        raise HTTPException(400, "site_id is required")
    await _require_site(db, tid, body.site_id)
    slug = body.slug.strip().lower() or body.title.strip().lower()
    if not slug:
        raise HTTPException(400, "slug or title is required")
    if body.page_type not in _WEBSITE_PAGE_TYPES:
        raise HTTPException(400, f"unsupported page_type: {body.page_type}")
    existing = await db.scalar(select(ErpWebsitePage).where(
        ErpWebsitePage.tenant_id == tid,
        ErpWebsitePage.site_id == body.site_id,
        ErpWebsitePage.slug == slug))
    if existing:
        raise HTTPException(409, "page slug already exists in this site")
    page = ErpWebsitePage(tenant_id=tid, site_id=body.site_id, slug=slug,
                          title=body.title.strip() or slug,
                          page_type=body.page_type, content=body.content,
                          status=body.status, sort_order=body.sort_order,
                          seo_title=body.seo_title,
                          seo_description=body.seo_description,
                          published_at=(_now() if body.status == "published"
                                        else None))
    db.add(page)
    await db.flush()
    record_audit(db, auth, action="website.page.created",
                 entity_type="website_page", entity_id=page.id,
                 after={"slug": slug, "title": page.title})
    await db.commit()
    return {"ok": True, "id": page.id}


@router.put("/website/pages/{page_id}")
async def website_update_page(page_id: str, body: WebsitePageIn,
                              auth: AuthContext = Depends(_erp_operator),
                              db=Depends(get_db_erp)):
    tid = auth.tenant_id
    page = await db.scalar(select(ErpWebsitePage).where(
        ErpWebsitePage.tenant_id == tid, ErpWebsitePage.id == page_id))
    if not page:
        raise HTTPException(404, "page not found")
    if body.site_id and body.site_id != page.site_id:
        await _require_site(db, tid, body.site_id)
        page.site_id = body.site_id
    slug = body.slug.strip().lower()
    if slug and slug != page.slug:
        existing = await db.scalar(select(ErpWebsitePage).where(
            ErpWebsitePage.tenant_id == tid,
            ErpWebsitePage.site_id == page.site_id,
            ErpWebsitePage.slug == slug))
        if existing:
            raise HTTPException(409, "page slug already exists in this site")
        page.slug = slug
    if body.page_type in _WEBSITE_PAGE_TYPES:
        page.page_type = body.page_type
    if body.title.strip():
        page.title = body.title.strip()
    page.content = body.content
    if body.status in ("draft", "published"):
        page.status = body.status
        page.published_at = (page.published_at if body.status == "published"
                             else None)
        if body.status == "published" and not page.published_at:
            page.published_at = _now()
    page.sort_order = body.sort_order
    page.seo_title = body.seo_title
    page.seo_description = body.seo_description
    record_audit(db, auth, action="website.page.updated",
                 entity_type="website_page", entity_id=page.id,
                 after={"slug": page.slug, "status": page.status})
    await db.commit()
    return {"ok": True, "id": page.id}


@router.delete("/website/pages/{page_id}")
async def website_delete_page(page_id: str,
                              auth: AuthContext = Depends(_erp_operator),
                              db=Depends(get_db_erp)):
    page = await db.scalar(select(ErpWebsitePage).where(
        ErpWebsitePage.tenant_id == auth.tenant_id,
        ErpWebsitePage.id == page_id))
    if not page:
        raise HTTPException(404, "page not found")
    record_audit(db, auth, action="website.page.deleted",
                 entity_type="website_page", entity_id=page_id,
                 after={"slug": page.slug})
    await db.delete(page)
    await db.commit()
    return {"ok": True}


@router.post("/website/pages/{page_id}/publish")
async def website_publish_page(page_id: str,
                               body: dict,
                               auth: AuthContext = Depends(_erp_operator),
                               db=Depends(get_db_erp)):
    page = await db.scalar(select(ErpWebsitePage).where(
        ErpWebsitePage.tenant_id == auth.tenant_id,
        ErpWebsitePage.id == page_id))
    if not page:
        raise HTTPException(404, "page not found")
    status = (body or {}).get("status", "published")
    if status not in ("draft", "published"):
        raise HTTPException(400, "status must be draft or published")
    page.status = status
    page.published_at = _now() if status == "published" else None
    record_audit(db, auth, action="website.page.published",
                 entity_type="website_page", entity_id=page_id,
                 after={"status": status})
    await db.commit()
    return {"ok": True, "id": page.id, "status": status}


# ---- 多语言内容 ------------------------------------------------
@router.get("/website/i18n")
async def website_list_i18n(site_id: str = "", ref_type: str = "",
                            ref_id: str = "",
                            auth: AuthContext = Depends(get_auth),
                            db=Depends(get_db_erp)):
    stmt = select(ErpWebsiteI18n).where(
        ErpWebsiteI18n.tenant_id == auth.tenant_id)
    if site_id:
        stmt = stmt.where(ErpWebsiteI18n.site_id == site_id)
    if ref_type:
        stmt = stmt.where(ErpWebsiteI18n.ref_type == ref_type)
    if ref_id:
        stmt = stmt.where(ErpWebsiteI18n.ref_id == ref_id)
    rows = (await db.scalars(stmt.order_by(ErpWebsiteI18n.locale,
                                           ErpWebsiteI18n.field))).all()
    return {"items": [_i18n_public(r) for r in rows]}


@router.put("/website/i18n/{item_id}")
async def website_update_i18n(item_id: str, body: WebsiteI18nIn,
                              auth: AuthContext = Depends(_erp_operator),
                              db=Depends(get_db_erp)):
    row = await db.scalar(select(ErpWebsiteI18n).where(
        ErpWebsiteI18n.tenant_id == auth.tenant_id,
        ErpWebsiteI18n.id == item_id))
    if not row:
        raise HTTPException(404, "i18n item not found")
    row.value = body.value
    row.translated = bool(body.translated)
    row.auto_translated = bool(body.auto_translated)
    await db.commit()
    return {"ok": True, "id": row.id, "translated": row.translated}


@router.post("/website/i18n/generate")
async def website_i18n_generate(body: WebsiteI18nGenerateIn,
                                auth: AuthContext = Depends(_erp_operator),
                                db=Depends(get_db_erp)):
    """AI 批量翻译：site 或 page 的默认语言内容 → 目标语种（失败降级）。"""
    tid = auth.tenant_id
    site = await _require_site(db, tid, body.site_id)
    src_locale = site.default_locale
    if body.ref_type == "site":
        ref_id = site.id
        source_fields = {"name": site.name, "seo_title": site.seo_title,
                         "footer_text": site.footer_text}
    elif body.ref_type == "page":
        page = await db.scalar(select(ErpWebsitePage).where(
            ErpWebsitePage.tenant_id == tid, ErpWebsitePage.id == body.ref_id))
        if not page:
            raise HTTPException(404, "page not found")
        ref_id = page.id
        source_fields = {"title": page.title, "seo_description":
                         page.seo_description, "content": page.content}
    else:
        raise HTTPException(400, "ref_type must be site or page")
    targets = [loc for loc in body.locales
               if loc in _WEBSITE_LOCALES and loc != src_locale]
    generated = failed = skipped = 0
    for locale in targets:
        for field, src in source_fields.items():
            if not (src or "").strip():
                continue
            if field == "content" and len(src) > 6000:
                skipped += 1  # 长内容避免超时，交人工/分块处理
                continue
            existing = await db.scalar(select(ErpWebsiteI18n).where(
                ErpWebsiteI18n.tenant_id == tid,
                ErpWebsiteI18n.site_id == site.id,
                ErpWebsiteI18n.ref_type == body.ref_type,
                ErpWebsiteI18n.ref_id == ref_id,
                ErpWebsiteI18n.locale == locale,
                ErpWebsiteI18n.field == field))
            if existing and existing.translated and not body.overwrite:
                skipped += 1
                continue
            system = ("You are a professional e-commerce website translator. "
                      "Translate the given JSON object field values from "
                      f"{src_locale} to {locale}. Keep HTML/markdown syntax "
                      "and placeholders unchanged. Respond with a JSON object "
                      "containing the same keys.")
            translated = await erp_ai.agent_json(
                tid, db, system,
                json.dumps({field: src}, ensure_ascii=False),
                temperature=0.2)
            if not translated or field not in translated:
                failed += 1
                continue
            value = str(translated.get(field) or src)
            if existing is None:
                existing = ErpWebsiteI18n(
                    tenant_id=tid, site_id=site.id,
                    ref_type=body.ref_type, ref_id=ref_id,
                    locale=locale, field=field)
                db.add(existing)
            existing.value = value
            existing.translated = True
            existing.auto_translated = True
            generated += 1
    await db.commit()
    return {"ok": True, "site_id": site.id, "ref_type": body.ref_type,
            "ref_id": ref_id, "generated": generated, "skipped": skipped,
            "failed": failed, "ai_enabled": erp_ai.ai_enabled()}


# ---- 渠道店铺 --------------------------------------------------
@router.get("/website/stores")
async def website_list_stores(channel: str = "",
                              auth: AuthContext = Depends(get_auth),
                              db=Depends(get_db_erp)):
    stmt = select(ErpChannelStore).where(
        ErpChannelStore.tenant_id == auth.tenant_id)
    if channel:
        stmt = stmt.where(ErpChannelStore.channel == channel)
    rows = (await db.scalars(stmt.order_by(ErpChannelStore.channel,
                                           ErpChannelStore.created_at))).all()
    return {"stores": [_store_public(r) for r in rows]}


@router.post("/website/stores")
async def website_create_store(body: ChannelStoreIn,
                               auth: AuthContext = Depends(_erp_operator),
                               db=Depends(get_db_erp)):
    tid = auth.tenant_id
    channel = body.channel.strip().lower()
    if channel not in _WEBSITE_STORE_CHANNELS:
        raise HTTPException(400, f"unsupported channel: {channel}")
    store_code = body.store_code.strip()
    if not store_code:
        raise HTTPException(400, "store_code is required")
    existing = await db.scalar(select(ErpChannelStore).where(
        ErpChannelStore.tenant_id == tid,
        ErpChannelStore.channel == channel,
        ErpChannelStore.store_code == store_code))
    if existing:
        raise HTTPException(409, "store already exists for this channel")
    store = ErpChannelStore(tenant_id=tid, channel=channel,
                            store_code=store_code,
                            store_name=body.store_name.strip() or store_code,
                            region=body.region.strip(), currency=body.currency,
                            status=body.status, auth_status=body.auth_status,
                            external_shop_id=body.external_shop_id.strip(),
                            website_site_id=body.website_site_id.strip(),
                            note=body.note)
    db.add(store)
    await db.flush()
    record_audit(db, auth, action="website.store.created",
                 entity_type="channel_store", entity_id=store.id,
                 after={"channel": channel, "store_code": store_code})
    await db.commit()
    return {"ok": True, "id": store.id}


@router.put("/website/stores/{store_id}")
async def website_update_store(store_id: str, body: ChannelStoreIn,
                               auth: AuthContext = Depends(_erp_operator),
                               db=Depends(get_db_erp)):
    tid = auth.tenant_id
    store = await db.scalar(select(ErpChannelStore).where(
        ErpChannelStore.tenant_id == tid, ErpChannelStore.id == store_id))
    if not store:
        raise HTTPException(404, "store not found")
    if body.channel and body.channel != store.channel:
        raise HTTPException(400, "channel cannot be changed")
    store.store_code = body.store_code.strip() or store.store_code
    store.store_name = body.store_name.strip() or store.store_name
    store.region = body.region.strip()
    store.currency = body.currency or store.currency
    store.status = body.status
    store.auth_status = body.auth_status
    store.external_shop_id = body.external_shop_id.strip()
    store.website_site_id = body.website_site_id.strip()
    store.note = body.note
    record_audit(db, auth, action="website.store.updated",
                 entity_type="channel_store", entity_id=store.id,
                 after={"store_name": store.store_name, "status": store.status})
    await db.commit()
    return {"ok": True, "id": store.id}


@router.delete("/website/stores/{store_id}")
async def website_delete_store(store_id: str,
                               auth: AuthContext = Depends(_erp_operator),
                               db=Depends(get_db_erp)):
    store = await db.scalar(select(ErpChannelStore).where(
        ErpChannelStore.tenant_id == auth.tenant_id,
        ErpChannelStore.id == store_id))
    if not store:
        raise HTTPException(404, "store not found")
    record_audit(db, auth, action="website.store.deleted",
                 entity_type="channel_store", entity_id=store_id,
                 after={"channel": store.channel})
    await db.delete(store)
    await db.commit()
    return {"ok": True}


@router.post("/website/stores/{store_id}/sync")
async def website_sync_store(store_id: str,
                             auth: AuthContext = Depends(_erp_operator),
                             db=Depends(get_db_erp)):
    store = await db.scalar(select(ErpChannelStore).where(
        ErpChannelStore.tenant_id == auth.tenant_id,
        ErpChannelStore.id == store_id))
    if not store:
        raise HTTPException(404, "store not found")
    if store.auth_status != "authorized":
        raise HTTPException(409, "store is not authorized, sync skipped")
    store.last_sync_at = _now()
    store.last_error = ""
    await enqueue_event(
        db, tenant_id=auth.tenant_id, event_type="website.store.sync.requested",
        idempotency_key=f"website-store-sync:{auth.tenant_id}:{store.id}:{_now().isoformat()}",
        aggregate_type="channel_store", aggregate_id=store.id,
        payload={"channel": store.channel, "store_code": store.store_code})
    record_audit(db, auth, action="website.store.sync",
                 entity_type="channel_store", entity_id=store.id,
                 after={"channel": store.channel})
    await db.commit()
    return {"ok": True, "id": store.id,
            "last_sync_at": store.last_sync_at.isoformat()}


# ============================================================
# 11. 网站管理 · SEO 优化（/v1/erp/website/seo/*）
#     健康度审计 / 待优化清单 / AI 批量生成 / sitemap·robots 状态
# ============================================================
_SEO_SCHEMA_TYPES = ["Organization", "Product", "FAQPage", "BreadcrumbList",
                     "ItemList", "Article"]
_SEO_TITLE_MAX, _SEO_DESC_MAX = 60, 160


class WebsiteSeoIn(BaseModel):
    primary_keywords: list[str] = Field(default_factory=list)
    meta_robots: str = "index,follow"
    schema_types: list[str] = Field(default_factory=list)
    robots_rules: list[dict] = Field(default_factory=list)
    brand_name: str = ""
    social_links: list[str] = Field(default_factory=list)


def _seo_public(seo: ErpWebsiteSeo | None) -> dict:
    if seo is None:
        return {"primary_keywords": [], "meta_robots": "index,follow",
                "schema_types": [], "robots_rules": [], "brand_name": "",
                "social_links": []}
    return {"primary_keywords": seo.primary_keywords or [],
            "meta_robots": seo.meta_robots,
            "schema_types": seo.schema_types or [],
            "robots_rules": seo.robots_rules or [],
            "brand_name": seo.brand_name,
            "social_links": seo.social_links or [],
            "updated_at": seo.updated_at.isoformat()}


async def _ensure_seo(db, tid: str, site_id: str) -> ErpWebsiteSeo:
    seo = await db.scalar(select(ErpWebsiteSeo).where(
        ErpWebsiteSeo.tenant_id == tid, ErpWebsiteSeo.site_id == site_id))
    if seo is None:
        seo = ErpWebsiteSeo(tenant_id=tid, site_id=site_id)
        db.add(seo)
        await db.flush()
    return seo


def _seo_audit(site: ErpWebsiteSite, pages: list, seo: ErpWebsiteSeo | None,
               i18n_total: int, i18n_done: int) -> dict:
    """SEO 健康度审计：站点字段 / 页面完成率 / 翻译覆盖率 / 配置项。"""
    checks: list[dict] = []
    ok = 0
    site_fields = [
        ("站点域名", bool(site.domain.strip()), "配置独立域名以提升收录与品牌"),
        ("SEO 标题", bool(site.seo_title.strip()), "建议 ≤60 字符，含核心关键词"),
        ("SEO 描述", bool(site.seo_description.strip()), "建议 ≤160 字符，提炼卖点"),
        ("SEO 关键词", bool(site.seo_keywords.strip()), "3-5 个核心词，逗号分隔"),
        ("品牌 Logo", bool(site.logo_url.strip()), "Organization 结构化数据需要 logo"),
    ]
    for label, passed, tip in site_fields:
        checks.append({"group": "站点基础", "item": label,
                       "status": "ok" if passed else "warn", "tip": tip})
        ok += passed
    page_total = len(pages)
    page_done = sum(1 for p in pages
                    if p.seo_title.strip() and p.seo_description.strip())
    if page_total:
        checks.append({
            "group": "页面 SEO",
            "item": f"{page_done}/{page_total} 页面已配标题+描述",
            "status": "ok" if page_done == page_total else "warn",
            "tip": "缺失页面见「待优化清单」，可 AI 一键生成"})
        ok += (page_done == page_total)
    else:
        checks.append({"group": "页面 SEO", "item": "暂无 CMS 页面",
                       "status": "neutral",
                       "tip": "创建页面后可进行 SEO 配置"})
        ok += 1
    if i18n_total:
        rate = i18n_done / i18n_total
        checks.append({
            "group": "多语言",
            "item": f"翻译覆盖率 {round(rate * 100)}%",
            "status": "ok" if rate >= 0.8 else "warn",
            "tip": "目标 ≥80%，不足时用「多语言内容」Tab 的 AI 翻译补齐"})
        ok += (rate >= 0.8)
    else:
        checks.append({"group": "多语言", "item": "暂无翻译条目",
                       "status": "neutral",
                       "tip": "站点默认语言外暂未生成翻译"})
        ok += 1
    if seo is None or "Organization" not in (seo.schema_types or []):
        checks.append({
            "group": "结构化数据", "item": "未启用 Organization 标记",
            "status": "warn",
            "tip": "启用 Organization/Product/FAQPage 等 schema 提升富媒体展现"})
    else:
        checks.append({
            "group": "结构化数据",
            "item": f"已启用 {len(seo.schema_types)} 类 schema",
            "status": "ok",
            "tip": "保持与页面内容同源，勿虚构字段"})
        ok += 1
    if seo is None or not (seo.primary_keywords or []):
        checks.append({
            "group": "关键词", "item": "未配置核心关键词", "status": "warn",
            "tip": "配置 3-5 个目标市场关键词，供标题生成参考"})
    else:
        checks.append({
            "group": "关键词",
            "item": f"{len(seo.primary_keywords)} 个核心关键词",
            "status": "ok", "tip": "可随市场变化定期调整"})
        ok += 1
    total = len(checks)
    score = round(ok / total * 100) if total else 100
    needs = []
    for p in pages:
        missing = []
        if not p.seo_title.strip():
            missing.append("title")
        if not p.seo_description.strip():
            missing.append("description")
        if missing:
            needs.append({"id": p.id, "slug": p.slug, "title": p.title,
                          "missing": missing})
    return {"score": score, "checks": checks, "pending_pages": needs}


@router.get("/website/seo/{site_id}")
async def website_seo_get(site_id: str,
                          auth: AuthContext = Depends(get_auth),
                          db=Depends(get_db_erp)):
    site = await _require_site(db, auth.tenant_id, site_id)
    seo = await db.scalar(select(ErpWebsiteSeo).where(
        ErpWebsiteSeo.tenant_id == auth.tenant_id,
        ErpWebsiteSeo.site_id == site_id))
    return {"site_id": site_id, "config": _seo_public(seo)}


@router.put("/website/seo/{site_id}")
async def website_seo_update(site_id: str, body: WebsiteSeoIn,
                             auth: AuthContext = Depends(_erp_operator),
                             db=Depends(get_db_erp)):
    tid = auth.tenant_id
    site = await _require_site(db, tid, site_id)
    seo = await _ensure_seo(db, tid, site_id)
    seo.primary_keywords = [k.strip() for k in body.primary_keywords
                            if k.strip()][:20]
    seo.meta_robots = body.meta_robots.strip() or "index,follow"
    seo.schema_types = [s for s in body.schema_types
                        if s in _SEO_SCHEMA_TYPES]
    seo.robots_rules = body.robots_rules
    seo.brand_name = body.brand_name.strip()
    seo.social_links = [u.strip() for u in body.social_links
                        if u.strip().startswith("http")][:10]
    record_audit(db, auth, action="website.seo.updated",
                 entity_type="website_site", entity_id=site_id,
                 after={"keywords": len(seo.primary_keywords),
                        "schema_types": seo.schema_types})
    await db.commit()
    return {"ok": True, "site_id": site_id}


@router.get("/website/seo/{site_id}/audit")
async def website_seo_audit(site_id: str,
                            auth: AuthContext = Depends(get_auth),
                            db=Depends(get_db_erp)):
    tid = auth.tenant_id
    site = await _require_site(db, tid, site_id)
    seo = await db.scalar(select(ErpWebsiteSeo).where(
        ErpWebsiteSeo.tenant_id == tid, ErpWebsiteSeo.site_id == site_id))
    pages = (await db.scalars(select(ErpWebsitePage).where(
        ErpWebsitePage.tenant_id == tid,
        ErpWebsitePage.site_id == site_id))).all()
    i18n_rows = (await db.scalars(select(ErpWebsiteI18n).where(
        ErpWebsiteI18n.tenant_id == tid,
        ErpWebsiteI18n.site_id == site_id))).all()
    i18n_total = len(i18n_rows)
    i18n_done = sum(1 for r in i18n_rows if r.translated)
    return {"site_id": site_id, "audit": _seo_audit(
        site, pages, seo, i18n_total, i18n_done)}


@router.get("/website/seo/{site_id}/sitemap")
async def website_seo_sitemap(site_id: str,
                              auth: AuthContext = Depends(get_auth),
                              db=Depends(get_db_erp)):
    site = await _require_site(db, auth.tenant_id, site_id)
    ptid = await platform_tenant_id(db)
    n_products = (await db.scalar(select(func.count()).select_from(
        Product).where(Product.tenant_id == ptid,
                       Product.active.is_(True)))) or 0
    n_cats = (await db.scalar(select(func.count()).select_from(
        ShopCategory).where(ShopCategory.tenant_id == ptid,
                            ShopCategory.active.is_(True)))) or 0
    n_pages = (await db.scalar(select(func.count()).select_from(
        ErpWebsitePage).where(ErpWebsitePage.tenant_id == auth.tenant_id,
                              ErpWebsitePage.site_id == site_id))) or 0
    base = settings.PUBLIC_BASE_URL.rstrip("/")
    return {"site_id": site_id,
            "sitemap_url": f"{base}/sitemap.xml",
            "robots_url": f"{base}/robots.txt",
            "stats": {"products": int(n_products), "categories": int(n_cats),
                      "cms_pages": int(n_pages), "core_pages": 6}}


@router.get("/website/seo/{site_id}/robots")
async def website_seo_robots(site_id: str,
                             auth: AuthContext = Depends(get_auth),
                             db=Depends(get_db_erp)):
    site = await _require_site(db, auth.tenant_id, site_id)
    seo = await db.scalar(select(ErpWebsiteSeo).where(
        ErpWebsiteSeo.tenant_id == auth.tenant_id,
        ErpWebsiteSeo.site_id == site_id))
    base = settings.PUBLIC_BASE_URL.rstrip("/")
    lines = [f"# robots.txt preview for {site.domain or site.code}",
             "User-agent: *", "Allow: /",
             f"Sitemap: {base}/sitemap.xml"]
    for rule in (seo.robots_rules if seo else []):
        ua = rule.get("user_agent") or "*"
        lines.append(f"\nUser-agent: {ua}")
        for d in rule.get("disallow") or []:
            lines.append(f"Disallow: {d}")
        for a in rule.get("allow") or []:
            lines.append(f"Allow: {a}")
    return {"site_id": site_id, "content": "\n".join(lines),
            "extends_platform": True}


@router.post("/website/seo/{site_id}/generate")
async def website_seo_generate(site_id: str, body: dict,
                               auth: AuthContext = Depends(_erp_operator),
                               db=Depends(get_db_erp)):
    """AI 批量生成缺失 SEO 标题/描述（站点 + 页面），多语言自动翻译。

    AI 关闭或超时一律降级为 failed 计数，不阻断、不写入半成品。
    """
    tid = auth.tenant_id
    site = await _require_site(db, tid, site_id)
    seo = await db.scalar(select(ErpWebsiteSeo).where(
        ErpWebsiteSeo.tenant_id == tid, ErpWebsiteSeo.site_id == site_id))
    keywords = (seo.primary_keywords if seo else None) or []
    kw_hint = ("；核心关键词：" + "、".join(keywords[:5])) if keywords else ""
    locales = [loc for loc in site.locales if loc != site.default_locale]
    overwrite = bool((body or {}).get("overwrite"))
    pages_limit = int((body or {}).get("pages_limit") or 50)
    generated = skipped = failed = 0

    async def _translate(ref_type: str, ref_id: str, field: str,
                         value: str) -> int:
        """把默认语言文案翻译到目标语种，写 i18n 表；返回写入条数。"""
        n = 0
        for locale in locales:
            existing = await db.scalar(select(ErpWebsiteI18n).where(
                ErpWebsiteI18n.tenant_id == tid,
                ErpWebsiteI18n.site_id == site.id,
                ErpWebsiteI18n.ref_type == ref_type,
                ErpWebsiteI18n.ref_id == ref_id,
                ErpWebsiteI18n.locale == locale,
                ErpWebsiteI18n.field == field))
            if existing and existing.translated and not overwrite:
                continue
            tr = await erp_ai.agent_json(
                tid, db,
                "You are a professional e-commerce SEO translator. Translate "
                f"the SEO text from {site.default_locale} to {locale}. Keep "
                "under the same length limit, preserve brand names and "
                "keywords. Respond with JSON {\"value\": \"...\"}.",
                json.dumps({"value": value}, ensure_ascii=False),
                temperature=0.2)
            if not tr or not str(tr.get("value") or "").strip():
                continue
            if existing is None:
                existing = ErpWebsiteI18n(
                    tenant_id=tid, site_id=site.id, ref_type=ref_type,
                    ref_id=ref_id, locale=locale, field=field)
                db.add(existing)
            existing.value = str(tr["value"]).strip()
            existing.translated = True
            existing.auto_translated = True
            n += 1
        return n

    async def _gen_seo(prompt_ctx: dict, field: str) -> str | None:
        """生成单字段 SEO 文案；失败返回 None。"""
        if field == "seo_title":
            rule = "Title max 60 chars."
        elif field == "seo_description":
            rule = "Description max 160 chars."
        else:
            rule = "List 5 short primary keywords separated by commas, " \
                   "for cross-border e-commerce."
        out = await erp_ai.agent_json(
            tid, db,
            "You are a senior e-commerce SEO specialist for cross-border "
            "stores. Generate a concise, keyword-aware value. "
            f"{rule} "
            "Respond with JSON {\"value\": \"...\"}.",
            json.dumps(prompt_ctx, ensure_ascii=False), temperature=0.4)
        return str(out.get("value") or "").strip() if out else None

    # 1) 站点字段
    site_jobs = []
    if not site.seo_title.strip() or overwrite:
        site_jobs.append("seo_title")
    if not site.seo_description.strip() or overwrite:
        site_jobs.append("seo_description")
    if site_jobs:
        ctx = {"name": site.name, "domain": site.domain,
               "footer": site.footer_text, "keywords": keywords[:5],
               "fields": site_jobs}
        out = await erp_ai.agent_json(
            tid, db,
            "You are a senior e-commerce SEO specialist. Generate a JSON "
            "object with exactly the requested fields. Title max 60 chars, "
            "description max 160 chars." + kw_hint,
            json.dumps(ctx, ensure_ascii=False), temperature=0.4)
        if out:
            if "seo_title" in site_jobs and str(out.get("seo_title") or "").strip():
                site.seo_title = str(out["seo_title"]).strip()[:_SEO_TITLE_MAX * 2]
                generated += 1
            if ("seo_description" in site_jobs
                    and str(out.get("seo_description") or "").strip()):
                site.seo_description = str(out["seo_description"]).strip()[:_SEO_DESC_MAX * 3]
                generated += 1
            for field in ("seo_title", "seo_description"):
                val = getattr(site, field, "")
                if val.strip() and field in site_jobs:
                    generated += await _translate(
                        "site", site.id, field, val)
        else:
            failed += len(site_jobs)
    else:
        skipped += 1  # 站点 SEO 字段已完整
    # 站点关键词（缺失时生成）
    if not keywords and not site.seo_keywords.strip():
        kw = await _gen_seo(
            {"name": site.name, "domain": site.domain,
             "goal": "list 5 primary keywords for cross-border B2B store"},
            "seo_keywords")
        if kw:
            site.seo_keywords = kw
            site_seo = await _ensure_seo(db, tid, site.id)
            site_seo.primary_keywords = [k.strip() for k in
                                         kw.replace("，", ",").split(",")
                                         if k.strip()][:10]
            generated += 1
        else:
            failed += 1
    else:
        skipped += 1  # 关键词已配置

    # 2) 页面字段（只处理缺失或 overwrite）
    pages = (await db.scalars(select(ErpWebsitePage).where(
        ErpWebsitePage.tenant_id == tid, ErpWebsitePage.site_id == site_id)
        .order_by(ErpWebsitePage.sort_order).limit(pages_limit))).all()
    for page in pages:
        page_jobs = []
        if not page.seo_title.strip() or overwrite:
            page_jobs.append("seo_title")
        if not page.seo_description.strip() or overwrite:
            page_jobs.append("seo_description")
        if not page_jobs:
            skipped += 1
            continue
        ctx = {"page_title": page.title, "page_type": page.page_type,
               "site_name": site.name, "content_head": page.content[:400],
               "keywords": keywords[:5], "fields": page_jobs}
        out = await erp_ai.agent_json(
            tid, db,
            "You are a senior e-commerce SEO specialist. Generate a JSON "
            "object with exactly the requested fields for this page. Title "
            "max 60 chars, description max 160 chars." + kw_hint,
            json.dumps(ctx, ensure_ascii=False), temperature=0.4)
        if not out:
            failed += len(page_jobs)
            continue
        if "seo_title" in page_jobs and str(out.get("seo_title") or "").strip():
            page.seo_title = str(out["seo_title"]).strip()[:_SEO_TITLE_MAX * 2]
            generated += 1
        if ("seo_description" in page_jobs
                and str(out.get("seo_description") or "").strip()):
            page.seo_description = str(out["seo_description"]).strip()[:_SEO_DESC_MAX * 3]
            generated += 1
        for field in ("seo_title", "seo_description"):
            val = getattr(page, field, "")
            if val.strip() and field in page_jobs:
                generated += await _translate("page", page.id, field, val)
    await db.commit()
    return {"ok": True, "site_id": site_id, "generated": generated,
            "skipped": skipped, "failed": failed,
            "ai_enabled": erp_ai.ai_enabled()}


# ============================================================
# 12. 商家店铺面板（Shopify 式多商家）：本租户店铺状态与前台可见性
# ============================================================
@router.get("/shop-profile")
async def erp_shop_profile(auth: AuthContext = Depends(get_auth),
                           db=Depends(get_db_erp)):
    """当前商家租户的店铺状态：名称/slug/状态/抽成/前台链接 + 商品可见性。

    - 无店铺行 → 返回 shop=None，前端提示入驻申请
    - 店铺非 active → 商品前台不可见（即使 active=True）
    """
    tid = auth.tenant_id
    shop = await db.scalar(select(SellerShop).where(
        SellerShop.tenant_id == tid))
    n_total = (await db.scalar(select(func.count()).select_from(
        Product).where(Product.tenant_id == tid))) or 0
    n_active = (await db.scalar(select(func.count()).select_from(
        Product).where(Product.tenant_id == tid,
                       Product.active.is_(True)))) or 0
    if shop is None:
        return {"shop": None, "product_total": int(n_total),
                "product_active": int(n_active),
                "frontend_visible": False,
                "storefront_url": "",
                "hint": "该租户尚未开通店铺，请在平台管理端提交入驻申请"}
    active = shop.status == "active"
    base = settings.PUBLIC_BASE_URL.rstrip("/")
    return {
        "shop": {"id": shop.id, "store_name": shop.store_name,
                 "store_slug": shop.store_slug, "store_logo": shop.store_logo,
                 "description": shop.description, "status": shop.status,
                 "commission_rate_bps": shop.commission_rate_bps,
                 "store_names": shop.names or {}},
        "product_total": int(n_total), "product_active": int(n_active),
        "frontend_visible": bool(active and n_active > 0),
        "storefront_url": f"{base}/shop/{shop.store_slug}" if active else "",
        "hint": ("营业中" if active else
                 ("审核通过，等待激活" if shop.status == "approved" else
                  ("入驻审核中" if shop.status == "apply" else
                   ("入驻被拒绝，可重新申请" if shop.status == "rejected"
                    else "店铺已冻结")))),
    }


class ShopApplyIn(BaseModel):
    store_name: str = Field(..., min_length=2, max_length=128)
    store_slug: str = Field("", max_length=64)
    store_logo: str = Field("", max_length=512)
    description: str = Field("", max_length=2000)
    contact_email: str = Field("", max_length=255)
    store_names: dict = Field(default_factory=dict)   # 多语言店铺名 {locale: 名}


@router.post("/shop-apply")
async def erp_shop_apply(body: ShopApplyIn,
                         auth: AuthContext = Depends(_erp_operator),
                         db=Depends(get_db_erp)):
    """商家提交入驻申请（Shopify 式多商家）。

    - 未开店/被拒（rejected）→ 创建/重置 apply 行，等待平台审核
    - 已开店（active）或审核通过（approved）→ 409
    - 审核中（apply）→ 允许更新资料重新提交
    """
    tid = auth.tenant_id
    ptid = await platform_tenant_id(db)
    if tid == ptid:
        raise HTTPException(400, "platform shop is managed by system")
    shop = await db.scalar(select(SellerShop).where(
        SellerShop.tenant_id == tid))
    if shop and shop.status in ("active", "approved"):
        raise HTTPException(409, f"shop already {shop.status}")
    slug = body.store_slug.strip().lower() \
        or (body.store_name.strip().lower().replace(" ", "-"))
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,62}[a-z0-9]", slug):
        raise HTTPException(400, "store_slug must be 3-64 chars, "
                                 "lowercase letters/digits/hyphens")
    dup = await db.scalar(select(SellerShop).where(
        SellerShop.store_slug == slug, SellerShop.tenant_id != tid))
    if dup:
        raise HTTPException(409, "store_slug already taken")
    if shop is None:
        shop = SellerShop(tenant_id=tid, store_name=body.store_name.strip(),
                          store_slug=slug, status="apply")
        db.add(shop)
    else:
        shop.store_name = body.store_name.strip()
        shop.store_slug = slug
    shop.store_logo = body.store_logo.strip()
    shop.description = body.description.strip()
    shop.contact_email = body.contact_email.strip()
    shop.names = body.store_names
    shop.status = "apply"
    await db.flush()
    record_audit(db, auth, action="website.shop.apply",
                 entity_type="seller_shop", entity_id=shop.id,
                 after={"store_name": shop.store_name,
                        "store_slug": shop.store_slug})
    await db.commit()
    return {"ok": True, "shop_id": shop.id, "status": "apply",
            "store_slug": shop.store_slug}


# ============================================================
# 13. 商家结算（分账）：余额 / 台账流水 / 提现申请
# ============================================================
def _payout_public(p: SellerPayout) -> dict:
    return {"id": p.id, "tenant_id": p.tenant_id,
            "amount_cents": p.amount_cents, "currency": p.currency,
            "status": p.status, "method": p.method,
            "account_info": p.account_info, "seller_note": p.seller_note,
            "admin_note": p.admin_note, "external_ref": p.external_ref,
            "created_at": p.created_at.isoformat(),
            "settled_at": p.settled_at.isoformat() if p.settled_at else None}


class PayoutRequestIn(BaseModel):
    amount_cents: int = Field(..., gt=0)
    method: str = Field("bank", max_length=32)
    account_info: str = Field("", max_length=512)
    note: str = Field("", max_length=255)


@router.get("/settlement")
async def erp_settlement_overview(auth: AuthContext = Depends(get_auth),
                                  db=Depends(get_db_erp)):
    """结算总览：可提现余额 + 累计销售/抽成/退款/提现 + 最近 20 条流水。"""
    from MAPstore.backend.platform_services.shop_settlement import seller_balance
    tid = auth.tenant_id
    summary = await seller_balance(db, tid)
    rows = (await db.scalars(select(SellerLedgerEntry).where(
        SellerLedgerEntry.tenant_id == tid)
        .order_by(SellerLedgerEntry.created_at.desc()).limit(20))).all()
    shop = await db.scalar(select(SellerShop).where(
        SellerShop.tenant_id == tid))
    return {
        **summary,
        "commission_rate_bps": int(shop.commission_rate_bps) if shop else 0,
        "recent": [{"id": e.id, "entry_type": e.entry_type,
                    "order_no": e.order_no, "amount_cents": e.amount_cents,
                    "currency": e.currency, "memo": e.memo,
                    "created_at": e.created_at.isoformat()} for e in rows],
    }


@router.get("/settlement/ledger")
async def erp_settlement_ledger(entry_type: str = "",
                                page: int = Query(1, ge=1),
                                page_size: int = Query(50, ge=1, le=200),
                                auth: AuthContext = Depends(get_auth),
                                db=Depends(get_db_erp)):
    """结算台账流水（分页，可按类型过滤）。"""
    stmt = select(SellerLedgerEntry).where(
        SellerLedgerEntry.tenant_id == auth.tenant_id)
    if entry_type:
        stmt = stmt.where(SellerLedgerEntry.entry_type == entry_type)
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = (await db.scalars(
        stmt.order_by(SellerLedgerEntry.created_at.desc())
        .offset((page - 1) * page_size).limit(page_size))).all()
    return {"total": int(total or 0), "page": page, "page_size": page_size,
            "entries": [{"id": e.id, "entry_type": e.entry_type,
                        "ref_id": e.ref_id, "order_no": e.order_no,
                        "amount_cents": e.amount_cents,
                        "currency": e.currency,
                        "commission_rate_bps": e.commission_rate_bps,
                        "memo": e.memo,
                        "created_at": e.created_at.isoformat()}
                        for e in rows]}


def _report_csv(rep: dict) -> str:
    """商家收入报表 → CSV 文本（含 BOM，便于 Excel 直接打开中文）。"""
    import csv
    import io

    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["期间", "销售额", "平台抽成", "退款冲回", "抽成返还",
                "提现冻结", "提现退回", "净收入", "净费率", "抽成率", "币种"])
    cur = rep.get("currency", "USD")
    for r in rep["rows"]:
        w.writerow([
            r["period"],
            f'{r["sales_cents"] / 100:.2f}',
            f'{r["commission_cents"] / 100:.2f}',
            f'{r["refund_cents"] / 100:.2f}',
            f'{r["commission_refund_cents"] / 100:.2f}',
            f'{r["payout_cents"] / 100:.2f}',
            f'{r["payout_reversal_cents"] / 100:.2f}',
            f'{r["net_cents"] / 100:.2f}',
            f'{r.get("net_rate", 0) * 100:.2f}%',
            f'{r.get("commission_rate", 0) * 100:.2f}%',
            cur,
        ])
    t = rep["totals"]
    w.writerow([
        "合计",
        f'{t["sales_cents"] / 100:.2f}',
        f'{t["commission_cents"] / 100:.2f}',
        f'{t["refund_cents"] / 100:.2f}',
        f'{t["commission_refund_cents"] / 100:.2f}',
        f'{t["payout_cents"] / 100:.2f}',
        f'{t["payout_reversal_cents"] / 100:.2f}',
        f'{t["net_cents"] / 100:.2f}',
        f'{t.get("net_rate", 0) * 100:.2f}%',
        f'{t.get("commission_rate", 0) * 100:.2f}%',
        cur,
    ])
    return "\ufeff" + buf.getvalue()


async def _erp_settlement_report_legacy(
    period: str = Query("month", pattern="^(month|day)$"),
    from_date: str = "", to_date: str = "",
    preset: str = Query("", pattern="^(|7d|30d|90d|quarter)$"),
    currency: str = "",
    limit: int = Query(0, ge=0, le=500),
    offset: int = Query(0, ge=0),
    fmt: str = Query("json", alias="format", pattern="^(json|csv)$"),
    auth: AuthContext = Depends(get_auth), db=Depends(get_db_erp)):
    """商家收入报表：按周期聚合（销售额/抽成/退款/提现/净收入），支持时间预设、币种过滤、分页与 CSV 导出。

    - preset: 7d/30d/90d/quarter（相对时间，覆盖 from_date）
    - limit/offset: 按日分桶长区间分页（limit 上限 500）
    - 基础频控：单租户 60 次/分钟，防高频拉取
    """
    from app.platform_services.ratelimit import allow
    from MAPstore.backend.platform_services.shop_settlement import income_report
    if not allow(f"income_report:{auth.tenant_id}", limit=60):
        from fastapi import HTTPException
        raise HTTPException(429, "请求过于频繁，请稍后再试")
    rep = await income_report(db, auth.tenant_id, period or "month",
                              from_date or None, to_date or None,
                              preset or None, currency or None,
                              limit or None, offset)
    if fmt == "csv":
        fname = f"merchant_income_report_{period}"
        if preset:
            fname += f"_{preset}"
        fname += ".csv"
        return Response(content=_report_csv(rep),
                        media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{fname}"'})
    return rep


@router.get("/settlement/report")
async def erp_settlement_report(
    period: str = Query("month", pattern="^(month|day)$"),
    from_date: str = "", to_date: str = "",
    preset: str = Query("", pattern="^(|7d|30d|90d|quarter)$"),
    currency: str = "",
    limit: int = Query(0, ge=0, le=500),
    offset: int = Query(0, ge=0),
    fmt: str = Query("json", alias="format", pattern="^(json|csv)$"),
    auth: AuthContext = Depends(get_auth), db=Depends(get_db_erp)):
    return await _run_endpoint_data_api(
        "settlement_report", auth, db,
        lambda a, d: _erp_settlement_report_legacy(
            period, from_date, to_date, preset, currency, limit, offset,
            fmt, a, d), dimensions=("tenant", "env", "day"),
        shaper=lambda value: shape_endpoint_response("settlement_report", value))


@router.get("/payouts")
async def erp_list_payouts(auth: AuthContext = Depends(get_auth),
                           db=Depends(get_db_erp)):
    """本商家提现单列表。"""
    rows = (await db.scalars(select(SellerPayout).where(
        SellerPayout.tenant_id == auth.tenant_id)
        .order_by(SellerPayout.created_at.desc()).limit(100))).all()
    return {"payouts": [_payout_public(p) for p in rows]}


@router.post("/payouts")
async def erp_request_payout(body: PayoutRequestIn,
                             auth: AuthContext = Depends(_erp_operator),
                             db=Depends(get_db_erp)):
    """提现申请：校验可提现余额 → 建单并冻结金额。"""
    from MAPstore.backend.platform_services.shop_settlement import request_payout
    shop = await db.scalar(select(SellerShop).where(
        SellerShop.tenant_id == auth.tenant_id))
    if shop is None or shop.status != "active":
        raise HTTPException(400, "shop must be active to request payout")
    payout = await request_payout(db, auth.tenant_id, body.amount_cents,
                                  body.method, body.account_info, body.note)
    record_audit(db, auth, action="settlement.payout.request",
                 entity_type="seller_payout", entity_id=payout.id,
                 after={"amount_cents": payout.amount_cents})
    await db.commit()
    return {"ok": True, "payout": _payout_public(payout)}


# ============================================================
# 14. CRM（跨境 B2B 客户管理 + Agent 智能）
# ============================================================
class CrmContactIn(BaseModel):
    name: str = ""
    company: str = ""
    email: str = ""
    phone: str = ""
    country: str = ""
    language: str = "en"
    timezone: str = "UTC"
    currency: str = "USD"
    tags: list[str] = []
    segment: str = ""
    status: str = "lead"
    note: str = ""


class CrmInteractionIn(BaseModel):
    contact_id: str
    channel: str = "note"
    direction: str = "out"
    summary: str = ""
    sentiment: str = ""


class CrmTaskIn(BaseModel):
    contact_id: str
    task_type: str = "follow_up"
    priority: str = "normal"
    due_at: str | None = None
    note: str = ""


class CrmEnrichIn(BaseModel):
    orders_summary: str = ""


class CrmDraftIn(BaseModel):
    context: str = ""
    lang: str = ""


def _contact_public(c: CrmContact) -> dict:
    return {
        "id": c.id, "name": c.name, "company": c.company, "email": c.email,
        "phone": c.phone, "country": c.country, "language": c.language,
        "timezone": c.timezone, "currency": c.currency, "tags": c.tags or [],
        "segment": c.segment, "lifetime_value_cents": c.lifetime_value_cents,
        "order_count": c.order_count,
        "last_order_at": c.last_order_at.isoformat() if c.last_order_at else None,
        "health_score": c.health_score, "ai_summary": c.ai_summary,
        "status": c.status, "note": c.note,
        "created_at": c.created_at.isoformat(),
        "updated_at": c.updated_at.isoformat(),
    }


def _interaction_public(i: CrmInteraction) -> dict:
    return {
        "id": i.id, "contact_id": i.contact_id, "channel": i.channel,
        "direction": i.direction, "summary": i.summary,
        "sentiment": i.sentiment, "agent_drafted": i.agent_drafted,
        "created_at": i.created_at.isoformat(),
    }


def _task_public(t: CrmTask) -> dict:
    return {
        "id": t.id, "contact_id": t.contact_id, "task_type": t.task_type,
        "priority": t.priority,
        "due_at": t.due_at.isoformat() if t.due_at else None,
        "done": t.done, "note": t.note,
        "created_at": t.created_at.isoformat(),
    }


@router.get("/crm/contacts")
async def crm_list_contacts(
    search: str = "", tag: str = "", status: str = "", segment: str = "",
    page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200),
    auth: AuthContext = Depends(_erp_operator), db=Depends(get_db_erp)):
    """联系人列表（搜索 / 标签 / 状态 / 分群过滤）。"""
    stmt = select(CrmContact).where(CrmContact.tenant_id == auth.tenant_id)
    if status:
        stmt = stmt.where(CrmContact.status == status)
    if segment:
        stmt = stmt.where(CrmContact.segment == segment)
    if tag:
        stmt = stmt.where(cast(CrmContact.tags, String).like(f'%"{tag}"%'))
    if search:
        like = f"%{search}%"
        stmt = stmt.where((CrmContact.name.ilike(like))
                          | (CrmContact.company.ilike(like))
                          | (CrmContact.email.ilike(like)))
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = (await db.scalars(
        stmt.order_by(CrmContact.updated_at.desc())
        .offset((page - 1) * page_size).limit(page_size))).all()
    return {"total": int(total or 0), "page": page, "page_size": page_size,
            "contacts": [_contact_public(c) for c in rows]}


@router.post("/crm/contacts")
async def crm_create_contact(body: CrmContactIn,
                              auth: AuthContext = Depends(_erp_operator),
                              db=Depends(get_db_erp)):
    c = CrmContact(tenant_id=auth.tenant_id, **body.model_dump())
    db.add(c)
    await db.commit()
    await db.refresh(c)
    record_audit(db, auth, action="crm.contact.create",
                 entity_type="crm_contact", entity_id=c.id,
                 after={"name": c.name})
    return {"ok": True, "contact": _contact_public(c)}


@router.get("/crm/contacts/{contact_id}")
async def crm_get_contact(contact_id: str,
                          auth: AuthContext = Depends(_erp_operator),
                          db=Depends(get_db_erp)):
    c = await db.scalar(select(CrmContact).where(
        CrmContact.id == contact_id, CrmContact.tenant_id == auth.tenant_id))
    if not c:
        raise HTTPException(404, "contact not found")
    return {"contact": _contact_public(c)}


@router.put("/crm/contacts/{contact_id}")
async def crm_update_contact(contact_id: str, body: CrmContactIn,
                             auth: AuthContext = Depends(_erp_operator),
                             db=Depends(get_db_erp)):
    c = await db.scalar(select(CrmContact).where(
        CrmContact.id == contact_id, CrmContact.tenant_id == auth.tenant_id))
    if not c:
        raise HTTPException(404, "contact not found")
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(c, k, v)
    c.updated_at = _now()
    await db.commit()
    await db.refresh(c)
    return {"ok": True, "contact": _contact_public(c)}


@router.delete("/crm/contacts/{contact_id}")
async def crm_delete_contact(contact_id: str,
                             auth: AuthContext = Depends(_erp_operator),
                             db=Depends(get_db_erp)):
    c = await db.scalar(select(CrmContact).where(
        CrmContact.id == contact_id, CrmContact.tenant_id == auth.tenant_id))
    if not c:
        raise HTTPException(404, "contact not found")
    await db.execute(delete(CrmInteraction).where(
        CrmInteraction.contact_id == contact_id,
        CrmInteraction.tenant_id == auth.tenant_id))
    await db.execute(delete(CrmTask).where(
        CrmTask.contact_id == contact_id, CrmTask.tenant_id == auth.tenant_id))
    await db.delete(c)
    await db.commit()
    return {"ok": True}


@router.post("/crm/contacts/{contact_id}/enrich")
async def crm_enrich_contact(contact_id: str, body: CrmEnrichIn,
                             auth: AuthContext = Depends(_erp_operator),
                             db=Depends(get_db_erp)):
    """Agent 富集：标签 / 分群 / 健康分 / 摘要（网关不可用降级保留原值）。"""
    c = await db.scalar(select(CrmContact).where(
        CrmContact.id == contact_id, CrmContact.tenant_id == auth.tenant_id))
    if not c:
        raise HTTPException(404, "contact not found")
    out = await erp_ai.crm_enrich_contact(
        auth.tenant_id, db, _contact_public(c), body.orders_summary)
    if out:
        if out.get("tags"):
            c.tags = out["tags"]
        if out.get("segment"):
            c.segment = out["segment"]
        if out.get("health_score") is not None:
            c.health_score = int(out["health_score"])
        if out.get("summary"):
            c.ai_summary = out["summary"]
        if out.get("next_action"):
            c.note = (c.note + "\n" if c.note else "") + "AI下一步: " + out["next_action"]
        c.updated_at = _now()
        await db.commit()
        await db.refresh(c)
    return {"ok": True, "contact": _contact_public(c),
            "ai": out, "ai_enabled": erp_ai.ai_enabled()}


@router.post("/crm/contacts/{contact_id}/draft-followup")
async def crm_draft_followup(contact_id: str, body: CrmDraftIn,
                             auth: AuthContext = Depends(_erp_operator),
                             db=Depends(get_db_erp)):
    """Agent 多语言跟进草稿（写入互动时间线，标记 agent_drafted）。"""
    c = await db.scalar(select(CrmContact).where(
        CrmContact.id == contact_id, CrmContact.tenant_id == auth.tenant_id))
    if not c:
        raise HTTPException(404, "contact not found")
    lang = body.lang or c.language or "en"
    text = await erp_ai.crm_draft_followup(
        auth.tenant_id, db, _contact_public(c), body.context, lang)
    if text:
        db.add(CrmInteraction(tenant_id=auth.tenant_id, contact_id=c.id,
                              channel="email", direction="out",
                              summary=text[:1000], agent_drafted=True))
        await db.commit()
    return {"ok": True, "message": text, "ai_enabled": erp_ai.ai_enabled()}


@router.post("/crm/contacts/{contact_id}/next-action")
async def crm_next_best_action(contact_id: str,
                               auth: AuthContext = Depends(_erp_operator),
                               db=Depends(get_db_erp)):
    """Agent 下一步最佳动作：基于客户与近期互动推荐。"""
    c = await db.scalar(select(CrmContact).where(
        CrmContact.id == contact_id, CrmContact.tenant_id == auth.tenant_id))
    if not c:
        raise HTTPException(404, "contact not found")
    rows = (await db.scalars(select(CrmInteraction).where(
        CrmInteraction.contact_id == contact_id,
        CrmInteraction.tenant_id == auth.tenant_id)
        .order_by(CrmInteraction.created_at.desc()).limit(10))).all()
    out = await erp_ai.crm_next_best_action(
        auth.tenant_id, db, _contact_public(c),
        [_interaction_public(i) for i in rows])
    return {"ok": True, "action": out, "ai_enabled": erp_ai.ai_enabled()}


@router.post("/crm/interactions")
async def crm_create_interaction(body: CrmInteractionIn,
                                 auth: AuthContext = Depends(_erp_operator),
                                 db=Depends(get_db_erp)):
    c = await db.scalar(select(CrmContact).where(
        CrmContact.id == body.contact_id,
        CrmContact.tenant_id == auth.tenant_id))
    if not c:
        raise HTTPException(404, "contact not found")
    i = CrmInteraction(tenant_id=auth.tenant_id, **body.model_dump())
    db.add(i)
    await db.commit()
    await db.refresh(i)
    record_audit(db, auth, action="crm.interaction.create",
                 entity_type="crm_interaction", entity_id=i.id,
                 after={"channel": i.channel})
    return {"ok": True, "interaction": _interaction_public(i)}


@router.get("/crm/contacts/{contact_id}/timeline")
async def crm_timeline(contact_id: str,
                       auth: AuthContext = Depends(_erp_operator),
                       db=Depends(get_db_erp)):
    c = await db.scalar(select(CrmContact).where(
        CrmContact.id == contact_id, CrmContact.tenant_id == auth.tenant_id))
    if not c:
        raise HTTPException(404, "contact not found")
    rows = (await db.scalars(select(CrmInteraction).where(
        CrmInteraction.contact_id == contact_id,
        CrmInteraction.tenant_id == auth.tenant_id)
        .order_by(CrmInteraction.created_at.desc()).limit(100))).all()
    return {"interactions": [_interaction_public(i) for i in rows]}


@router.get("/crm/tasks")
async def crm_list_tasks(status: str = "", contact_id: str = "",
                         auth: AuthContext = Depends(_erp_operator),
                         db=Depends(get_db_erp)):
    stmt = select(CrmTask).where(CrmTask.tenant_id == auth.tenant_id)
    if status == "open":
        stmt = stmt.where(CrmTask.done.is_(False))
    elif status == "done":
        stmt = stmt.where(CrmTask.done.is_(True))
    if contact_id:
        stmt = stmt.where(CrmTask.contact_id == contact_id)
    rows = (await db.scalars(stmt.order_by(
        CrmTask.due_at.asc().nullslast(), CrmTask.created_at.desc()))).all()
    return {"tasks": [_task_public(t) for t in rows]}


@router.post("/crm/tasks")
async def crm_create_task(body: CrmTaskIn,
                          auth: AuthContext = Depends(_erp_operator),
                          db=Depends(get_db_erp)):
    c = await db.scalar(select(CrmContact).where(
        CrmContact.id == body.contact_id,
        CrmContact.tenant_id == auth.tenant_id))
    if not c:
        raise HTTPException(404, "contact not found")
    due = None
    if body.due_at:
        due = datetime.fromisoformat(body.due_at) if "T" in body.due_at \
            else datetime.fromisoformat(body.due_at + "T00:00:00")
    t = CrmTask(tenant_id=auth.tenant_id, contact_id=body.contact_id,
                task_type=body.task_type, priority=body.priority,
                due_at=due, note=body.note)
    db.add(t)
    await db.commit()
    await db.refresh(t)
    return {"ok": True, "task": _task_public(t)}


@router.patch("/crm/tasks/{task_id}")
async def crm_update_task(task_id: str, body: dict,
                          auth: AuthContext = Depends(_erp_operator),
                          db=Depends(get_db_erp)):
    t = await db.scalar(select(CrmTask).where(
        CrmTask.id == task_id, CrmTask.tenant_id == auth.tenant_id))
    if not t:
        raise HTTPException(404, "task not found")
    if "done" in body:
        t.done = bool(body["done"])
    if "note" in body:
        t.note = body["note"]
    if "priority" in body:
        t.priority = body["priority"]
    await db.commit()
    await db.refresh(t)
    return {"ok": True, "task": _task_public(t)}


async def _crm_overview_legacy(auth: AuthContext = Depends(_erp_operator),
                               db=Depends(get_db_erp)):
    """CRM 总览：联系人总数 / 流失风险数 / 未完成任务 / 分状态分布。"""
    tid = auth.tenant_id
    total = await db.scalar(select(func.count()).select_from(
        select(CrmContact).where(CrmContact.tenant_id == tid).subquery()))
    at_risk = await db.scalar(select(func.count()).select_from(
        select(CrmContact).where(CrmContact.tenant_id == tid,
                                 CrmContact.health_score < 50).subquery()))
    by_status = (await db.execute(select(CrmContact.status, func.count())
                   .where(CrmContact.tenant_id == tid)
                   .group_by(CrmContact.status))).all()
    open_tasks = await db.scalar(select(func.count()).select_from(
        select(CrmTask).where(CrmTask.tenant_id == tid,
                              CrmTask.done.is_(False)).subquery()))
    return {"total_contacts": int(total or 0), "at_risk": int(at_risk or 0),
            "open_tasks": int(open_tasks or 0),
            "by_status": {s: int(n) for s, n in by_status}}


@router.get("/crm/overview")
async def crm_overview(auth: AuthContext = Depends(_erp_operator),
                       db=Depends(get_db_erp)):
    return await _run_endpoint_data_api(
        "crm_overview", auth, db, _crm_overview_legacy,
        dimensions=("tenant", "env"),
        shaper=lambda value: shape_endpoint_response("crm_overview", value))


# ============================================================
# C1-4 搜索同义词：服务层在 shop_catalog.synonyms，此处仅薄封装
# ============================================================
class ShopSearchSynonymIn(BaseModel):
    term: str
    aliases: list[str] = []


def _search_synonym_public(row) -> dict:
    return {
        "id": row.id,
        "term": row.term,
        "aliases": list(row.aliases or []),
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


@router.get("/shop/search-synonyms")
async def list_shop_search_synonyms(auth: AuthContext = Depends(get_auth),
                                    db=Depends(get_db_erp)):
    from MAPstore.services.shop_catalog.synonyms import list_synonyms
    rows = await list_synonyms(db, tenant_id=auth.tenant_id)
    return {"synonyms": [_search_synonym_public(row) for row in rows]}


@router.post("/shop/search-synonyms")
async def upsert_shop_search_synonym(req: ShopSearchSynonymIn,
                                     auth: AuthContext = Depends(_erp_admin),
                                     db=Depends(get_db_erp)):
    from MAPstore.services.shop_catalog.synonyms import upsert_synonym
    try:
        row = await upsert_synonym(
            db, tenant_id=auth.tenant_id, term=req.term, aliases=req.aliases)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    await db.commit()
    await invalidate_prefix(f"cat:list:{auth.tenant_id}|")
    return _search_synonym_public(row)


@router.delete("/shop/search-synonyms/{synonym_id}")
async def delete_shop_search_synonym(synonym_id: str,
                                     auth: AuthContext = Depends(_erp_admin),
                                     db=Depends(get_db_erp)):
    from MAPstore.services.shop_catalog.synonyms import delete_synonym
    ok = await delete_synonym(
        db, tenant_id=auth.tenant_id, synonym_id=synonym_id)
    if not ok:
        raise HTTPException(404, "synonym not found")
    await db.commit()
    await invalidate_prefix(f"cat:list:{auth.tenant_id}|")
    return {"ok": True}
