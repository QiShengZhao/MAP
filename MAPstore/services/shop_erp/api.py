"""shop-erp commerce API (products, inventory, fulfillment and trade docs).

九大商户运营模块均按 JWT + RLS 的 ``tenant_id`` 隔离：产品、库存、供应商、
采购、采集、跨平台导入、刊登、履约与统计。电商服务拥有这些业务事实；独立
Agent 平台只能经认证的内部 MCP 读取受控事实；电商写入仍由其权威 API
或界面执行，不把资金、履约或目录变更委托给 MCP。

设计要点：
- 可选的 LLM 文案/分析增强经 ``erp_ai.py`` 调用，受 ``ERP_AI_ENABLED`` 控制，
  失败时回退规则/默认值，绝不是交易或履约的单点故障，也不是 Agent Runtime。
- 订单（orders）属买家租户：打单发货用 service 会话（session_factory，
  is_service=true）跨租户读取，并按「商品归属本商户店铺」过滤，不破坏 RLS。
- ERP 出入库同步 Product / ProductVariant.stock（总可售 = 各仓 qty 之和）。
- 图片走 MinIO（object_storage），URL 为 /v1/erp/images/ 读取端点回源，
  无需公开对象存储域名，稳定可控；未来配 CDN 可平滑切换。
"""
from __future__ import annotations
from MAPstore.services.shop_erp.carrier_routing import order_shipping_flags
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
from datetime import datetime, timedelta, timezone
from typing import Literal

import httpx
from fastapi import (APIRouter, Depends, Header, HTTPException, Query, Request,
                     UploadFile)
from fastapi.responses import Response
from pydantic import (BaseModel, ConfigDict, Field, ValidationError,
                      field_validator, model_validator)
from sqlalchemy import String, and_, cast, delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from MAPstore.services.product_edit_version import edit_version

from MAPstore.runtime.analytics_client import analytics_client as analytics_data_api
from MAPstore.runtime.auth import AuthContext, get_auth, require_role
from MAPstore.core.config import settings
from MAPstore.backend.domain.erp_models import (
    ErpCollectionTask,
    ErpFulfillmentBatch, ErpFulfillmentItem, ErpCarrier,
    ErpChannelListing, ErpInventory, ErpListingTask, ErpMigrationTask,
    ErpAuditEvent, ErpChannelConnection, ErpOutboxEvent,
    ErpProductExtra, ErpPurchaseInspection, ErpPurchaseReconciliation,
    ErpPurchaseReturn,
    ErpPurchaseShipment,
    ErpReplenishmentPlan,
    ErpSupplierFollowUpTask, ErpSupplierOffer,
    ErpSupplierWebhookEvent,
    ErpProductImage, ErpPurchaseItem, ErpPurchaseOrder, ErpStockMovement,
    ErpSupplier, ErpWarehouse, ErpWebsiteI18n, ErpWebsitePage,
    ErpWebsiteSeo, ErpWebsiteSite, ErpChannelStore,
    CrmAccount, CrmContact, CrmDeal, CrmDealStageHistory, CrmInteraction, CrmTask,
    CrmPipeline, CrmPipelineStage,
    CrmPropertyDefinition, CrmSavedView,
)
from MAPstore.backend.domain.e2_customers import (
    CustomerPointsLedger, CustomerProfile, CustomerStoreCredit,
    CustomerSubscription,
)
from MAPstore.backend.domain.e3_b2b import B2bQuoteRequest
from MAPstore.backend.domain.fulfillment_saga_models import (
    ErpFulfillmentSaga,
    ErpYunExpressBookingReceipt,
)
from MAPstore.backend.domain.marketing_models import (
    FlowEnrollment, MarketingConsent, MarketingConsentHistory,
    MarketingDelivery, MarketingEvent,
)
from MAPstore.core.database import get_db_for, session_for
from MAPstore.core.db_bindings import ERP
from MAPstore.services.shop_erp.order_client import erp_order_client
from MAPstore.core.object_storage import object_storage
from MAPstore.core.redis_client import redis_client
from MAPstore.runtime.commerce_authority_client import commerce_authority_client as platform_client
from MAPstore.runtime.catalog_client import CommerceCatalogClient as CatalogClient, catalog_client
from MAPstore.core.dto import ns
from MAPstore.core.cache import invalidate_prefix
from MAPstore.services.shop_common import platform_tenant_id
from MAPstore.contracts import order as order_contract
from MAPstore.services.shop_erp import erp_pure as pure
from MAPstore.services.shop_erp.audit import record_audit
from MAPstore.services.shop_erp.events import enqueue_event, enqueue_price_changed
from MAPstore.services.shop_erp.stock_ops import InsufficientStockError, atomic_adjust_stock
from MAPstore.services.shop_erp.fulfillment_saga import (
    dispatch_pending_fulfillment_sagas, enqueue_fulfillment_saga)
from MAPstore.services.shop_erp.carrier_refs import resolve_carrier_code
from MAPstore.services.shop_erp.fulfillment_rules import (
    active_fulfillment_rules, first_matching_rule)
from MAPstore.services.shop_erp.carrier_routing import (
    _api_type, carrier_readiness, destination_country, select_carrier)
from MAPstore.services.shop_erp.yunexpress_integration import (
    cancel_yunexpress_waybill, yunexpress_shipment_status)
from MAPstore.services.shop_erp.purchase_lead_time import derive_expected_at
from MAPstore.services.shop_erp.warehouse_routing import (
    route_fulfillment_package)
from MAPstore.backend.platform_services.tracking17 import (
    TRACK17_CARRIER_CATALOG_URL, fetch_track17_carrier_catalog)
from MAPstore.services.shop_erp.connectors import (
    channel_kind, connector_channels, connector_runtime_status, get_connector)

log = logging.getLogger("api.shop.erp")
router = APIRouter(prefix="/v1/erp", tags=["shop-erp"])
get_db_erp = get_db_for(ERP)
_erp_operator = require_role("owner", "admin", "operator", "manager")
_erp_admin = require_role("owner", "admin")
_SUPPLIER_CHANNELS = {"1688", "alibaba", "factory", "wholesaler"}
_MAX_SUPPLIER_PRODUCT_FILTER_IDS = 10_000

_CHANNEL_DISPLAY_NAMES = {
    "self": "自有商城",
    "1688": "1688",
    "alibaba": "Alibaba.com",
    "factory": "工厂直连",
    "wholesaler": "批发商直连",
    "amazon": "Amazon",
    "shopify": "Shopify",
    "temu": "Temu",
    "tiktok": "TikTok Shop",
    "manual": "供应商跟进回调",
}


def _connection_capabilities(channel: str, status: str,
                             config: dict | None = None) -> dict[str, bool]:
    """Expose only capabilities that the service can actually perform.

    Tenant-supplied ``capabilities`` used to be echoed back verbatim, which
    made a row with arbitrary JSON look like a live sales-channel integration.
    The connector implementation and a verified sync now own this projection.
    """
    kind = channel_kind(channel)
    follow_up_ready = bool(
        status in {"configured", "connected"} and
        (config or {}).get("follow_up_url"))
    if channel == "self":
        return {"catalog": True, "inventory": True,
                "orders": True, "fulfillment": True}
    if kind == "service":
        return {"supplier_follow_up": follow_up_ready}
    if status != "connected":
        return ({"supplier_follow_up": True}
                if channel in _SUPPLIER_CHANNELS and follow_up_ready else {})
    if kind == "supply":
        return {"catalog_import": True,
                **({"supplier_follow_up": True} if follow_up_ready else {})}
    if kind == "external":
        return {"catalog": True, "inventory": True, "orders": True}
    return {}


def _channel_connection_view(row: ErpChannelConnection | None, channel: str) -> dict:
    """Build an operator-facing, fail-closed channel state.

    Runtime credentials being present do not make a tenant connection live.
    ``connected`` is emitted only after a successful sync; missing credentials
    and unknown/stubbed channels stay visibly ``not_configured`` or
    ``unavailable`` even if an older DB row says otherwise.
    """
    channel = (channel or "").strip().lower()
    runtime = connector_runtime_status(channel)
    kind = str(runtime["kind"])
    saved_status = str(getattr(row, "status", "") or "")
    config = dict(getattr(row, "config_json", {}) or {})
    saved_provider = str(getattr(row, "provider", "") or "")
    saved_error = str(getattr(row, "last_error", "") or "")

    if channel == "self":
        status = "connected" if saved_status != "unavailable" else "unavailable"
        reason = (saved_error or runtime["reason"] if status == "unavailable"
                  else runtime["reason"])
    elif kind == "service":
        if row is None or not config.get("follow_up_url"):
            status = "not_configured"
            reason = "未配置供应商跟进回调地址；该服务不支持商城同步"
        else:
            # A callback may be saved, but no marketplace synchronization has
            # been attempted or implied by that configuration.
            status = "configured"
            reason = runtime["reason"]
    elif runtime["availability"] != "ready":
        status = str(runtime["availability"])
        reason = str(runtime["reason"])
    elif row is None or not saved_provider:
        status = "not_configured"
        reason = "尚未为当前商户配置此渠道连接"
    elif saved_status == "connected":
        status = "connected"
        reason = "最近一次同步已成功完成"
    elif saved_status in {"error", "unavailable"}:
        status = "unavailable"
        reason = saved_error or "最近一次同步未能完成，请检查渠道凭据和远端服务"
    else:
        status = "configured"
        reason = "配置已保存，尚未完成一次成功同步验证"

    # A registered connector with runtime-ready credentials may retry an
    # unavailable remote after a failed attempt.  Unknown channels, missing
    # credentials and service-only callbacks stay non-syncable.  Without this
    # distinction an honest failure would accidentally become a permanent UI
    # dead end until somebody edits the database row by hand.
    can_retry_unavailable = bool(
        status == "unavailable" and row is not None and saved_provider)
    sync_enabled = bool(runtime["sync_enabled"] and
                        (status in {"configured", "connected"} or
                         can_retry_unavailable))
    return {
        "channel": channel,
        "provider": saved_provider or str(runtime["provider"]),
        "display_name": (str(getattr(row, "display_name", "") or "") or
                         _CHANNEL_DISPLAY_NAMES.get(channel, channel)),
        "status": status,
        "availability": str(runtime["availability"]),
        "sync_enabled": sync_enabled,
        "registered": bool(runtime["registered"]),
        "kind": kind,
        "status_reason": reason,
        "capabilities": _connection_capabilities(channel, status, config),
        "last_sync_at": (
            row.last_sync_at.isoformat() if row is not None and row.last_sync_at
            else None),
        # Keep legacy clients functional while ensuring the displayed error is
        # equally explicit for a missing/unsupported connector.
        "last_error": "" if status == "connected" else (saved_error or reason),
    }

_IMAGE_MIME = {"image/png": ".png", "image/jpeg": ".jpg",
               "image/webp": ".webp", "image/gif": ".gif"}
_IMAGE_MAX = 2 * 1024 * 1024


class _OptionalCommerceAI:
    """Lazy adapter for non-critical commerce LLM enhancements.

    Core commerce routes remain importable and ready when the optional LLM
    module is absent.  This adapter never loads the Agent Runtime.
    """

    def __getattr__(self, name):
        try:
            from MAPstore.services.shop_erp import erp_ai
        except (ImportError, ModuleNotFoundError):
            if name == "ai_enabled":
                return lambda: False

            async def _disabled(*args, **kwargs):
                return None
            return _disabled
        return getattr(erp_ai, name)


erp_ai = _OptionalCommerceAI()


def _now():
    return datetime.utcnow()


def _crm_audit_value(value):
    """Keep audit JSON serializable while retaining useful before/after data."""
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, list):
        return [_crm_audit_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _crm_audit_value(item) for key, item in value.items()}
    return value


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
                                 legacy, *, dimensions=()):
    """Run a legacy source adapter behind the common Data API boundary."""
    _ensure_endpoint_metric(metric)
    if _analytics_data_api_enabled():
        try:
            # 3I3 endpoints use their registered ADS/DWS query directly. The
            # legacy callable below is only the explicit opt-in fallback.
            result = await analytics_data_api.query_async(
                metric, tenant_id=auth.tenant_id, env="prod",
                dimensions={"dimensions": tuple(dimensions)}, shape=True)
            return result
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
    return {"categories": await catalog_client.categories(
        auth.tenant_id, db=db)}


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
    by_channel = {str(row.channel).strip().lower(): row for row in rows}
    # Show every registered ecommerce connector even before it has a tenant
    # record.  Operators can see "未配置" rather than assuming an absent row
    # represents a working default.  Retain legacy/unknown rows too, where
    # they are surfaced as "不可用" by the same projection.
    channels = ["self", *(
        channel for channel in connector_channels()
        if channel != "self")]
    channels.extend(sorted(channel for channel in by_channel
                           if channel not in set(channels)))
    out = [_channel_connection_view(by_channel.get(channel), channel)
           for channel in channels]
    return {"connections": out}


@router.put("/channels/connections/{channel}")
async def upsert_channel_connection(channel: str, body: ChannelConnectionIn,
                                    auth: AuthContext = Depends(_erp_operator),
                                    db=Depends(get_db_erp)):
    channel = channel.strip().lower()
    if not channel or channel == "self":
        raise HTTPException(400, "self channel is managed by the platform")
    runtime = connector_runtime_status(channel)
    if not runtime["registered"]:
        raise HTTPException(422, f"{channel} 渠道未注册连接器，无法配置或同步")
    if runtime["availability"] == "unavailable":
        raise HTTPException(422, str(runtime["reason"]))
    row = await db.scalar(select(ErpChannelConnection).where(
        ErpChannelConnection.tenant_id == auth.tenant_id,
        ErpChannelConnection.channel == channel))
    if row is None:
        row = ErpChannelConnection(tenant_id=auth.tenant_id, channel=channel)
        db.add(row)
    requested_provider = body.provider.strip()
    # The channel chooses its implementation.  Do not let an arbitrary UI
    # string claim an Amazon/1688/etc. connector was installed.
    row.provider = str(runtime["provider"]) if requested_provider else ""
    row.display_name = body.display_name.strip() or channel
    # 密钥必须进入专用 secret manager，不接受普通 ERP JSON 持久化。
    row.config_json = {k: v for k, v in body.config.items()
                       if k not in {"token", "secret", "access_token",
                     "client_secret"}}
    if channel_kind(channel) == "service":
        # Manual callbacks are intentionally service-only.  They retain their
        # real supplier-follow-up purpose without being presented as a live
        # catalog/order/inventory integration.
        row.provider = str(runtime["provider"])
        row.status = ("configured" if row.config_json.get("follow_up_url")
                      else "not_configured")
        row.last_error = ("" if row.status == "configured" else
                          "follow_up_url is required for manual callback")
    elif not row.provider:
        row.status = "not_configured"
        row.last_error = "provider is required"
    elif runtime["availability"] != "ready":
        row.status = "not_configured"
        row.last_error = str(runtime["reason"])
    else:
        # Saving fields is not a proof that the remote provider accepted them.
        # A later successful sync is the only transition to ``connected``.
        row.status = "configured"
        row.last_error = ""
    row.capabilities = _connection_capabilities(
        channel, row.status, row.config_json)
    if row.capabilities.get("supplier_follow_up"):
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
    return {"ok": True, "channel": channel, "status": row.status,
            "connection": _channel_connection_view(row, channel)}


@router.post("/channels/connections/{channel}/sync")
async def request_channel_sync(channel: str,
                               auth: AuthContext = Depends(_erp_operator),
                               db=Depends(get_db_erp)):
    """触发某渠道同步：按渠道类别分发给对应连接器执行（不再是空事件）。

    - self：双向打通——库存一致性核对 + 商城订单回流
    - 供货源（1688/alibaba/factory/wholesaler）：拉取商品并创建不可变导入预览；
      仅经显式 apply 才写入自营商城，不能借 Agent 旁路落库
    - 其他/未配置：fail closed，不伪报已连接
    """
    channel = channel.strip().lower()
    row = await db.scalar(select(ErpChannelConnection).where(
        ErpChannelConnection.tenant_id == auth.tenant_id,
        ErpChannelConnection.channel == channel))
    # Persist self-owner failures too.  The synthesized self row used to
    # return "connected" immediately after an owner RPC failed, which hid the
    # error on the next dashboard refresh.  A later retry can recover it.
    if row is None and channel == "self":
        runtime = connector_runtime_status(channel)
        row = ErpChannelConnection(
            tenant_id=auth.tenant_id, channel=channel,
            provider=str(runtime["provider"]),
            display_name=_CHANNEL_DISPLAY_NAMES["self"],
            status="configured")
        db.add(row)
    connection = _channel_connection_view(row, channel)
    kind = str(connection["kind"])
    if not connection["sync_enabled"]:
        # Do not call a StubConnector, send a request with incomplete
        # credentials, or pretend a manual supplier callback is a sales
        # channel.  The response is a successful *handling* of a denied sync,
        # but never a successful synchronization.
        status = (connection["status"] if connection["status"] in {
            "not_configured", "unavailable"} else "unavailable")
        last_error = str(connection["status_reason"])[:200]
        result = {"error": last_error, "connection": connection}
        if row is not None:
            if kind != "service":
                row.status = status
                row.last_error = last_error
                row.capabilities = _connection_capabilities(
                    channel, status, row.config_json)
            # A prohibited marketplace sync must not invalidate a separately
            # configured supplier follow-up callback.  Keep its service state
            # while returning ``unavailable`` for this requested action.
            row.last_sync_at = _now()
        record_audit(db, auth, action="channel.sync.denied",
                     entity_type="channel", entity_id=channel,
                     after={"status": status, "kind": kind,
                            "reason": last_error})
        await db.commit()
        return {"ok": False, "channel": channel, "status": status,
                "kind": kind, "result": result}

    connector = get_connector(channel)
    result: dict = {}
    last_error = ""
    try:
        if channel == "self":
            inv = await connector.sync_inventory(db=db, auth=auth)
            orders = await connector.pull_orders(db=db, auth=auth)
            result = {"inventory": inv.data, "orders": orders.data}
            failures = {
                name: item.error or f"{name} owner RPC failed"
                for name, item in (("inventory", inv), ("orders", orders))
                if not item.success
            }
            if failures:
                result["errors"] = failures
                last_error = "; ".join(
                    f"{name}: {error}" for name, error in failures.items())[:200]
                status = "unavailable"
            else:
                status = "connected"
        elif kind == "supply":
            # The ecommerce-owned data-transfer workflow is the only path
            # from a supplier feed into Catalog: provider pull -> immutable
            # preview -> explicit, idempotent apply.  It avoids the legacy
            # Agent Run side channel and leaves a human-review checkpoint for
            # pricing, compliance and existing active products.
            from MAPstore.services.shop_erp.data_transfer import (
                preview_import_products)

            preview = await preview_import_products(
                db, tenant_id=auth.tenant_id, shop_id=auth.tenant_id,
                source=channel, rows=None, auth=auth,
                operation_key=(
                    f"channel-preview:{auth.tenant_id}:{channel}:"
                    f"{_uuid.uuid4().hex}"),
            )
            result = {
                "mode": "import_preview",
                "requires_apply": True,
                "apply_endpoint": "/v1/erp/data-transfer/import/apply",
                **preview,
            }
            status = "connected"
        elif kind == "external":
            orders = await connector.pull_orders(db=db, auth=auth)
            inv = await connector.sync_inventory(db=db, auth=auth)
            result = {"orders": orders.data, "inventory": inv.data}
            failures = [item.error for item in (orders, inv)
                        if not item.success and item.error]
            status = "connected" if not failures else "unavailable"
            last_error = "; ".join(failures)[:200]
            if failures:
                result["errors"] = failures
        else:
            stub = await connector.health(db=db, auth=auth)
            result = stub.data
            status = "connected" if stub.success else "unavailable"
            last_error = "" if stub.success else (stub.error or
                                                   "channel is not configured")[:200]
            if last_error:
                result["error"] = last_error
    except Exception as ex:  # 连接器异常不阻断接口，记录到连接行
        log.warning("channel %s sync failed: %s", channel, ex)
        last_error = str(ex)[:200]
        status = "unavailable"
        result = {"error": last_error}
    if row is not None:
        row.status = status
        row.last_sync_at = _now()
        row.last_error = last_error
        row.capabilities = _connection_capabilities(
            channel, status, row.config_json)
    # ``preview_token`` is intentionally returned once to the authenticated
    # caller so it can confirm the frozen import, but is never persisted in
    # audit or outbox payloads.
    audit_result = dict(result)
    audit_result.pop("preview_token", None)
    record_audit(db, auth, action="channel.sync.requested",
                 entity_type="channel", entity_id=channel,
                 after={"status": status, "kind": kind,
                        "result": audit_result})
    await enqueue_event(
        db, tenant_id=auth.tenant_id, event_type="channel.sync.requested",
        idempotency_key=f"channel-sync:{auth.tenant_id}:{channel}:{_now().isoformat()}",
        aggregate_type="channel", aggregate_id=channel,
        payload={"channel": channel, "kind": kind, "status": status})
    await db.commit()
    return {"ok": status == "connected", "channel": channel,
            "status": status, "kind": kind,
            "result": result}


def _canonical_hs_code(value: object) -> str | None:
    if value is None or not str(value).strip():
        return None
    hs_code = re.sub(r"[.\-\s]", "", str(value).strip())
    if not re.fullmatch(r"[0-9]{6,10}", hs_code):
        raise ValueError("HS 编码须为 6 至 10 位数字")
    return hs_code


def _canonical_origin_country(value: object) -> str | None:
    if value is None or not str(value).strip():
        return None
    country = str(value).strip().upper()
    if not re.fullmatch(r"[A-Z]{2}", country):
        raise ValueError("原产国须为 ISO 3166-1 alpha-2 二字码")
    return country


def _canonical_currency(value: object) -> str | None:
    if value is None or not str(value).strip():
        return None
    currency = str(value).strip().upper()
    if not re.fullmatch(r"[A-Z]{3}", currency):
        raise ValueError("币种须为 3 位 ISO 4217 字母代码")
    return currency


def _required_offer_currency(value: object) -> str:
    """Fail closed when a selected supplier offer lacks a usable currency."""
    try:
        currency = _canonical_currency(value)
    except ValueError as exc:
        raise HTTPException(409, "supplier offer currency is invalid") from exc
    if not currency:
        raise HTTPException(409, "supplier offer currency is required")
    return currency


class ProductCreate(BaseModel):
    sale_policy: dict = Field(default_factory=dict)
    certifications: list[dict] = Field(default_factory=list)
    compliance_required: bool = False
    battery: bool = False
    payment_provider: Literal["stripe", "waffo"] = "stripe"
    operation_id: str = Field(default="", max_length=128)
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
    hs_code: str | None = None
    country_of_origin: str | None = None
    stock: int = Field(default=0, ge=0)
    safety_stock: int = Field(default=5, ge=0)
    # ERP 扩展
    barcode: str = ""
    purchase_price_cents: int = Field(default=0, ge=0)
    supplier_id: str = ""
    active: bool = True            # False 为草稿（不校验上架条件）
    slug: str | None = None

    _normalize_hs_code = field_validator("hs_code", mode="before")(
        _canonical_hs_code)
    _normalize_origin_country = field_validator(
        "country_of_origin", mode="before")(_canonical_origin_country)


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
    result = await catalog_client.create_product(
        {**body.model_dump(), "tenant_id": tid}, db=db)
    snapshot = result.get("product", result)
    product_id = snapshot["id"]
    e = await _ensure_extra(db, tid, product_id)
    e.barcode = body.barcode
    e.purchase_price_cents = body.purchase_price_cents
    e.supplier_id = body.supplier_id
    if body.stock > 0:
        warehouse_id = await _default_warehouse_or_none(db, tid)
        if warehouse_id:
            db.add(ErpInventory(
                tenant_id=tid, warehouse_id=warehouse_id,
                product_id=product_id, variant_id="", qty=body.stock))
            db.add(ErpStockMovement(
                tenant_id=tid, type="in", qty=body.stock,
                product_id=product_id, variant_id="",
                warehouse_id=warehouse_id, reason="product initial stock",
                ref_id=f"product-create:{product_id}", created_by=auth.user_id))
    await enqueue_event(db, tenant_id=tid, event_type="product.created",
                        idempotency_key=f"product:{product_id}:created:{body.operation_id or 'default'}",
                        aggregate_type="product", aggregate_id=product_id,
                        payload={"product_id": product_id, "active": snapshot.get("active", body.active),
                                 "operation_id": body.operation_id})
    await db.commit()
    await invalidate_prefix(f"cat:list:{tid}|")
    await invalidate_prefix("cat:tree:")
    return {"ok": True, "id": product_id}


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


def _stock_projection(product: dict, variants: list[dict]) -> dict:
    """Return the sellable-unit stock view without mutating the SPU master.

    Active SKUs are authoritative when present.  The raw SPU quantity is kept
    separately so callers can explain the source instead of presenting two
    contradictory stock numbers.
    """
    active_variants = [v for v in variants if bool(v.get("active"))]
    if variants:
        return {
            "stock": sum(int(v.get("stock", 0)) for v in active_variants),
            "reserved_stock": sum(int(v.get("reserved_stock", 0))
                                  for v in active_variants),
            "safety_stock": sum(int(v.get("safety_stock", 0))
                                for v in active_variants),
            "low_stock": any(int(v.get("stock", 0)) <=
                             int(v.get("safety_stock", 0))
                             for v in active_variants),
            "stock_source": "sku",
            "active_variants": active_variants,
        }
    stock = int(product.get("stock", 0))
    safety = int(product.get("safety_stock", 0))
    return {"stock": stock,
            "reserved_stock": int(product.get("reserved_stock", 0)),
            "safety_stock": safety, "low_stock": stock <= safety,
            "stock_source": "spu", "active_variants": []}


def _projected_replenishment(projection: dict, sales_30d: int) -> str:
    variants = projection["active_variants"]
    if variants:
        levels = [_replenishment(int(v.get("stock", 0)),
                                 int(v.get("safety_stock", 0)), 0)
                  for v in variants]
        if "high" in levels:
            return "high"
        if "mid" in levels:
            return "mid"
    return _replenishment(projection["stock"], projection["safety_stock"],
                          sales_30d)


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
    supplier_product_ids: list[str] | None = None
    if supplier_id:
        supplier_product_ids = list((await db.scalars(select(ErpProductExtra.product_id).where(
            ErpProductExtra.tenant_id == tid,
            ErpProductExtra.supplier_id == supplier_id,
        ).limit(_MAX_SUPPLIER_PRODUCT_FILTER_IDS + 1))).all())
        if len(supplier_product_ids) > _MAX_SUPPLIER_PRODUCT_FILTER_IDS:
            raise HTTPException(422, "supplier product filter exceeds 10000 items; refine the query")
    result = await catalog_client.list_products(
        tenant_id=tid, keyword=keyword or "", category_id=category_id or "",
        active=active, product_ids=supplier_product_ids,
        low_stock_only=low_stock_only, page=page, page_size=page_size, db=db)
    rows = result.get("products", [])
    ids = [p["id"] for p in rows]
    variant_rows = (await catalog_client.variants(
        tenant_id=tid, product_ids=ids, include_inactive=True, db=db)
        if ids else [])
    variants_by_product: dict[str, list[dict]] = {}
    for variant in variant_rows:
        variants_by_product.setdefault(str(variant.get("product_id", "")), []).append(variant)
    extras = {e.product_id: e for e in
              (await db.scalars(select(ErpProductExtra).where(
                  ErpProductExtra.tenant_id == tid,
                  ErpProductExtra.product_id.in_(ids)))).all()} if ids else {}
    suppliers = {s.id: s.name for s in
                 (await db.scalars(select(ErpSupplier).where(
                     ErpSupplier.tenant_id == tid))).all()}
    metrics = await _product_metrics(db, tid, ids)
    out = []
    for p in rows:
        e = extras.get(p["id"])
        product_variants = variants_by_product.get(p["id"], [])
        projection = _stock_projection(p, product_variants)
        active_variants = projection["active_variants"]
        sales_30d = metrics.get(p["id"], {}).get("sales_30d", 0)
        out.append({
            "id": p["id"], "name": p["name"], "category_id": p.get("category_id", ""),
            "price_cents": p["price_cents"], "currency": p["currency"],
            "stock": projection["stock"],
            "reserved_stock": projection["reserved_stock"],
            "safety_stock": projection["safety_stock"],
            "spu_stock": int(p.get("stock", 0)),
            "stock_source": projection["stock_source"],
            "low_stock": projection["low_stock"],
            "active": p["active"], "image_url": p.get("image_url", ""),
            "weight_g": p.get("weight_g", 0), "description": p.get("description", ""),
            "hs_code": p.get("hs_code"),
            "country_of_origin": p.get("country_of_origin"),
            "barcode": e.barcode if e else "",
            "purchase_price_cents": e.purchase_price_cents if e else 0,
            "supplier_name": suppliers.get(e.supplier_id, "") if e else "",
            "source_channel": e.source_channel if e else "self",
            "sales_30d": sales_30d,
            "in_transit": metrics.get(p["id"], {}).get("in_transit", 0),
            "listing_status": metrics.get(p["id"], {}).get("listing_status", "not_listed"),
            "variant_count": len(product_variants),
            "active_variant_count": len(active_variants),
            "in_stock_variant_count": sum(v.get("stock", 0) > 0 for v in active_variants),
            "min_price_cents": min((v.get("price_cents") or p.get("price_cents", 0) for v in active_variants), default=p.get("price_cents", 0)),
            "max_price_cents": max((v.get("price_cents") or p.get("price_cents", 0) for v in active_variants), default=p.get("price_cents", 0)),
            "variant_stock": projection["stock"],
            "storefront_ready": bool(
                p.get("active") and p.get("name") and p.get("category_id")
                and p.get("price_cents", 0) > 0
                and ((active_variants and projection["stock"] > 0)
                     if product_variants else projection["stock"] > 0)),
            "replenishment": _projected_replenishment(projection, sales_30d),
        })
    return {"total": result.get("total", len(out)), "page": page, "items": out}


class ProductUpdate(BaseModel):
    expected_version: str | None = None
    sale_policy: dict | None = None
    certifications: list[dict] | None = None
    compliance_required: bool | None = None
    battery: bool | None = None
    payment_provider: Literal["stripe", "waffo"] | None = None
    operation_id: str = Field(default="", max_length=128)
    name: str | None = None
    price_cents: int | None = Field(default=None, ge=0)
    currency: str | None = None
    category_id: str | None = None
    description: str | None = None
    weight_g: int | None = Field(default=None, ge=0)
    hs_code: str | None = None
    country_of_origin: str | None = None
    stock: int | None = Field(default=None, ge=0)
    safety_stock: int | None = Field(default=None, ge=0)
    active: bool | None = None
    names: dict | None = None            # 多语言 {locale: 名}（合并写）
    descriptions: dict | None = None     # 多语言 {locale: 描述}（合并写）
    slug: str | None = None
    option_names: list[str] | None = None

    _normalize_hs_code = field_validator("hs_code", mode="before")(
        _canonical_hs_code)
    _normalize_origin_country = field_validator(
        "country_of_origin", mode="before")(_canonical_origin_country)


@router.put("/products/{product_id}")
async def update_product(product_id: str, body: ProductUpdate,
                         auth: AuthContext = Depends(_erp_operator),
                         db=Depends(get_db_erp)):
    """编辑商品基本信息（部分字段更新）；写路径发事件并失效前台缓存。"""
    tid = auth.tenant_id
    patch = body.model_dump(exclude_unset=True)
    operation_id = patch.pop("operation_id", "")
    requested_stock = patch.pop("stock", None)
    current = await catalog_client.product(
        tenant_id=tid, product_id=product_id, db=db)
    if current is None:
        raise HTTPException(404, "product not found")
    names_patch = patch.pop("names", None)
    desc_patch = patch.pop("descriptions", None)
    if names_patch is not None:
        patch["names"] = names_patch
    if desc_patch is not None:
        patch["descriptions"] = desc_patch
    result = await catalog_client.update_product(
        tenant_id=tid, product_id=product_id, patch=patch,
        operation_id=operation_id, db=db)
    snapshot = result.get("product", result)
    if requested_stock is not None:
        delta = int(requested_stock) - int(current.get("stock", 0))
        if delta:
            warehouse_id = await _default_warehouse(db, tid)
            try:
                await atomic_adjust_stock(
                    db, tid, warehouse_id, product_id, "", delta, "adjust",
                    "product stock edit", ref_id=operation_id,
                    by=auth.user_id)
            except InsufficientStockError as exc:
                raise HTTPException(409, str(exc)) from exc
        snapshot["stock"] = requested_stock
    _validate_listing_ready(name=snapshot["name"], price_cents=snapshot["price_cents"],
                            category_id=snapshot.get("category_id", ""),
                            active=snapshot["active"])
    await enqueue_event(db, tenant_id=tid, event_type="product.updated",
                        idempotency_key=f"product:{product_id}:updated:{operation_id or _now().timestamp()}",
                        aggregate_type="product", aggregate_id=product_id,
                        payload={"product_id": product_id,
                                 "active": snapshot["active"], "operation_id": operation_id})
    await db.commit()
    await invalidate_prefix(f"cat:list:{tid}|")
    await invalidate_prefix("cat:tree:")
    return {"ok": True}


class ProductBatchIn(BaseModel):
    operation_id: str = Field(default="", max_length=128)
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
    result = await catalog_client.batch_products(
        tenant_id=tid, action=body.action, ids=body.ids,
        category_id=body.category_id or "", price_cents=body.price_cents,
        currency=body.currency or "", operation_id=body.operation_id, db=db)
    updated = int(result.get("updated", 0))
    failed: list[dict] = result.get("failed", [])
    if body.action == "delete":
        await db.execute(delete(ErpProductImage).where(
            ErpProductImage.tenant_id == tid, ErpProductImage.product_id.in_(body.ids)))
        await db.execute(delete(ErpProductExtra).where(
            ErpProductExtra.tenant_id == tid, ErpProductExtra.product_id.in_(body.ids)))
    await enqueue_event(db, tenant_id=tid, event_type="product.batch",
                        idempotency_key=f"product-batch:{tid}:{body.operation_id or _now().timestamp()}",
                        aggregate_type="product",
                        payload={"action": body.action, "ids": body.ids,
                                 "updated": updated, "operation_id": body.operation_id})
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
    "reserved_stock", "safety_stock", "weight_g", "hs_code",
    "country_of_origin", "active", "barcode",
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
    rows = await catalog_client.tenant_products(tid, limit=500, db=db)
    product_ids = [p["id"] for p in rows]
    variant_rows = (await catalog_client.variants(
        tenant_id=tid, product_ids=product_ids, include_inactive=True, db=db)
        if product_ids else [])
    variants_by_product: dict[str, list[dict]] = {}
    for variant in variant_rows:
        variants_by_product.setdefault(str(variant.get("product_id", "")), []).append(variant)
    projections = {p["id"]: _stock_projection(
        p, variants_by_product.get(p["id"], [])) for p in rows}
    needle = (keyword or "").casefold()
    rows = [p for p in rows
            if (not needle or needle in str(p.get("name", "")).casefold())
            and (not category_id or p.get("category_id") == category_id)
            and (active is None or bool(p.get("active")) is active)
            and (not low_stock_only or projections[p["id"]]["low_stock"])]
    extras = {e.product_id: e for e in (await db.scalars(select(ErpProductExtra).where(
        ErpProductExtra.tenant_id == tid,
        ErpProductExtra.product_id.in_([p["id"] for p in rows])))).all()}
    if supplier_id:
        rows = [p for p in rows
                if extras.get(p["id"]) and extras[p["id"]].supplier_id == supplier_id]
    suppliers = {s.id: s.name for s in (await db.scalars(select(ErpSupplier).where(
        ErpSupplier.tenant_id == tid))).all()}
    metrics = await _product_metrics(db, tid, [p["id"] for p in rows])
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(_PRODUCT_CSV_COLUMNS)
    for p in rows:
        e = extras.get(p["id"])
        m = metrics.get(p["id"], {})
        projection = projections[p["id"]]
        w.writerow([
            p["id"], p.get("name", ""), p.get("category_id", ""),
            p.get("price_cents", 0), p.get("currency", "USD"),
            projection["stock"], projection["reserved_stock"],
            projection["safety_stock"], p.get("weight_g", 0),
            p.get("hs_code") or "", p.get("country_of_origin") or "",
            int(bool(p.get("active"))),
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
    skipped = 0
    supplier_cache: dict[str, str] = {}
    catalog_rows: list[dict] = []
    extra_rows: list[dict] = []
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
        hs_code = (r.get("hs_code") or "").strip()
        country_of_origin = (r.get("country_of_origin") or "").strip()
        barcode = (r.get("barcode") or "").strip()
        pp = _csv_int(r.get("purchase_price_cents"), 0)
        sname = (r.get("supplier_name") or "").strip()
        active = (r.get("active") or "").strip().lower() not in ("0", "false", "no")
        if active and (price <= 0 or not cat):
            skipped += 1
            continue
        sid = ""
        if sname:
            sid = supplier_cache.get(sname)
            if sid is None:
                s = (await db.scalars(select(ErpSupplier).where(
                    ErpSupplier.tenant_id == tid, ErpSupplier.name == sname))).first()
                sid = s.id if s else ""
                supplier_cache[sname] = sid
        catalog_rows.append({"external_id": pid, "name": name,
                             "price_cents": price, "currency": currency,
                             "category_id": cat, "safety_stock": safety,
                             "weight_g": weight, "hs_code": hs_code,
                             "country_of_origin": country_of_origin,
                             "active": active})
        extra_rows.append({"barcode": barcode, "purchase_price_cents": pp,
                           "supplier_id": sid})
    result = ({"created": 0, "updated": 0, "products": []}
              if not catalog_rows else
              await catalog_client.import_products(
                  tenant_id=tid, rows=catalog_rows, source="erp-csv", db=db))
    for product, extra_values in zip(result.get("products", []), extra_rows):
        e = await _ensure_extra(db, tid, product["id"])
        e.barcode = extra_values["barcode"]
        e.purchase_price_cents = extra_values["purchase_price_cents"]
        e.supplier_id = extra_values["supplier_id"]
    created = int(result.get("created", 0))
    updated = int(result.get("updated", 0))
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
    variants = await catalog_client.variants(
        tenant_id=tid, product_ids=[product_id], include_inactive=True, db=db)
    images = (await db.scalars(select(ErpProductImage).where(
        ErpProductImage.tenant_id == tid,
        ErpProductImage.product_id == product_id)
        .order_by(ErpProductImage.is_primary.desc(),
                  ErpProductImage.sort_order))).all()
    projection = _stock_projection(p, variants)
    image_payload = [{"id": i.id, "url": i.url, "sort_order": i.sort_order,
                      "is_primary": i.is_primary, "source": "erp"}
                     for i in images]
    if not image_payload and p.get("image_url"):
        image_payload.append({"id": f"catalog:{product_id}",
                              "url": p["image_url"], "sort_order": 0,
                              "is_primary": True, "source": "catalog"})
    listings = (await db.scalars(select(ErpChannelListing).where(
        ErpChannelListing.tenant_id == tid,
        ErpChannelListing.product_id == product_id)
        .order_by(ErpChannelListing.channel))).all()
    return {"product": {
        "edit_version": edit_version(p),
        "default_safety_stock": p.get("safety_stock", 0),
        "id": p["id"], "name": p.get("name", ""),
        "payment_provider": p.get("payment_provider", "waffo"),
        "sale_policy": p.get("sale_policy") or {},
        "sale_review": p.get("sale_review") or {},
        "certifications": p.get("certifications") or [],
        "description": p.get("description", ""),
        "names": p.get("names", {}), "descriptions": p.get("descriptions", {}),
        "price_cents": p.get("price_cents", 0),
         "currency": p.get("currency", "USD"), "stock": projection["stock"],
         "reserved_stock": projection["reserved_stock"],
         "safety_stock": projection["safety_stock"],
         "spu_stock": int(p.get("stock", 0)),
         "stock_source": projection["stock_source"],
         "weight_g": p.get("weight_g", 0),
        "hs_code": p.get("hs_code"),
        "country_of_origin": p.get("country_of_origin"),
        "category_id": p.get("category_id", ""), "active": p.get("active", False),
        "image_url": p.get("image_url", ""),
        "compliance_required": p.get("compliance_required", False),
        "battery": p.get("battery", False),
        "certifications": p.get("certifications", []),
        "option_names": p.get("option_names", []),
        "barcode": e.barcode if e else "",
        "purchase_price_cents": e.purchase_price_cents if e else 0,
        "supplier_id": e.supplier_id if e else "",
        "tags": e.tags if e else [],
        "source_channel": e.source_channel if e else "self",
        "source_url": e.source_url if e else "",
    }, "variants": [{
        "id": v["id"], "sku": v.get("sku", ""), "barcode": v.get("barcode", ""), "options": v.get("options", {}),
        "price_cents": v.get("price_cents", 0), "stock": v.get("stock", 0),
         "reserved_stock": v.get("reserved_stock", 0),
         "safety_stock": v.get("safety_stock", 0), "weight_g": v.get("weight_g", 0),
        "image_url": v.get("image_url", ""), "active": v.get("active", False)}
        for v in variants],
         "images": image_payload,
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
    p = await catalog_client.product(tenant_id=tid, product_id=product_id, db=db)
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
    barcode: str = Field("", max_length=64)
    sku: str = Field(min_length=1, max_length=64)
    options: dict = Field(default_factory=dict)   # {"Size": "M", "Color": "Black"}
    price_cents: int = Field(default=0, ge=0)        # 0 = 随主档
    stock: int = Field(default=0, ge=0)
    safety_stock: int = Field(default=5, ge=0)
    weight_g: int = Field(default=0, ge=0)           # 0 = 随主档
    image_url: str = ""
    active: bool = True


class VariantUpdate(BaseModel):
    barcode: str | None = Field(None, max_length=64)
    sku: str | None = Field(None, min_length=1, max_length=64)
    options: dict | None = None
    price_cents: int | None = Field(None, ge=0)
    stock: int | None = Field(None, ge=0)
    safety_stock: int | None = Field(None, ge=0)
    weight_g: int | None = Field(None, ge=0)
    image_url: str | None = None
    active: bool | None = None


class VariantMatrixRow(VariantCreate):
    options: dict[str, str]
    price_cents: int = Field(0, ge=0, le=2147483647, strict=True)
    stock: int = Field(0, ge=0, le=2147483647, strict=True)
    safety_stock: int = Field(5, ge=0, le=2147483647, strict=True)
    weight_g: int = Field(0, ge=0, le=2147483647, strict=True)
    image_url: str = Field("", max_length=512)


class VariantSchemaUpdate(BaseModel):
    model_config = {"extra": "forbid"}
    option_names: list[str] = Field(max_length=5)
    expected_option_names: list[str]
    expected_options: dict[str, dict[str, str]]
    options: dict[str, dict[str, str]]


@router.post("/products/{product_id}/variant-schema")
async def update_variant_schema(product_id: str, body: VariantSchemaUpdate,
                                auth: AuthContext = Depends(_erp_operator)):
    return await catalog_client.update_variant_schema(tenant_id=auth.tenant_id,
        product_id=product_id, payload=body.model_dump())


class VariantMatrixCreate(BaseModel):
    option_names: list[str] = Field(min_length=1, max_length=5)
    variants: list[VariantMatrixRow] = Field(min_length=1, max_length=100)


async def _product_or_404(db, tid: str, product_id: str) -> dict:
    p = await catalog_client.product(
        tenant_id=tid, product_id=product_id, db=db)
    if not p:
        raise HTTPException(404, "product not found")
    return p


@router.post("/products/{product_id}/variants")
async def create_variant(product_id: str, body: VariantCreate,
                         auth: AuthContext = Depends(_erp_operator),
                         db=Depends(get_db_erp)):
    tid = auth.tenant_id
    result = await catalog_client.create_variant(
        tenant_id=tid, product_id=product_id, payload=body.model_dump(), db=db)
    return {"ok": True, "id": result["variant"]["id"]}


@router.post("/products/{product_id}/variants/matrix")
async def create_variant_matrix(product_id: str, body: VariantMatrixCreate,
                                auth: AuthContext = Depends(_erp_operator),
                                db=Depends(get_db_erp)):
    result = await catalog_client.create_variant_matrix(
        tenant_id=auth.tenant_id, product_id=product_id,
        option_names=body.option_names,
        variants=[row.model_dump() for row in body.variants], db=db)
    return {"ok": True, "created": result["created"],
            "variants": result.get("variants", [])}


@router.put("/products/{product_id}/variants/{variant_id}")
async def update_variant(product_id: str, variant_id: str,
                         body: VariantUpdate,
                         auth: AuthContext = Depends(_erp_operator),
                         db=Depends(get_db_erp)):
    tid = auth.tenant_id
    await catalog_client.update_variant(
        tenant_id=tid, product_id=product_id, variant_id=variant_id,
        payload=body.model_dump(exclude_unset=True), db=db)
    return {"ok": True}


@router.delete("/products/{product_id}/variants/{variant_id}")
async def delete_variant(product_id: str, variant_id: str,
                         auth: AuthContext = Depends(_erp_operator),
                         db=Depends(get_db_erp)):
    tid = auth.tenant_id
    await catalog_client.delete_variant(
        tenant_id=tid, product_id=product_id, variant_id=variant_id, db=db)
    return {"ok": True}


# ---------- 图片管理（MinIO + 商品图册） ----------
@router.post("/products/{product_id}/images/adopt")
async def adopt_catalog_image(product_id: str, auth: AuthContext = Depends(_erp_operator), db=Depends(get_db_erp)):
    """Explicitly bring the existing Catalog cover into the managed gallery."""
    p = await _product_or_404(db, auth.tenant_id, product_id)
    url = p.get("image_url")
    if not url:
        raise HTTPException(422, "商品没有主图")
    old = await db.scalar(select(ErpProductImage).where(ErpProductImage.tenant_id == auth.tenant_id,
        ErpProductImage.product_id == product_id, ErpProductImage.url == url))
    if not old:
        db.add(ErpProductImage(tenant_id=auth.tenant_id, product_id=product_id, image_key="", url=url, sort_order=0, is_primary=True))
        await db.commit()
    return {"ok": True}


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
    if cnt == 0:
        await catalog_client.update_product(
            tenant_id=tid, product_id=product_id,
            patch={"image_url": url}, db=db)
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
    await _product_or_404(db, tid, product_id)
    img = await db.scalar(select(ErpProductImage).where(
        ErpProductImage.tenant_id == tid,
        ErpProductImage.product_id == product_id,
        ErpProductImage.id == image_id))
    if not img:
        raise HTTPException(404, "image not found")
    variants = await catalog_client.variants(tenant_id=tid, product_ids=[product_id], include_inactive=True, db=db)
    if any(v.get("image_url") == img.url for v in variants):
        raise HTTPException(409, "图片正被 SKU 使用，请先替换对应 SKU 图片再删除")
    key, was_primary = img.image_key, img.is_primary
    await db.delete(img)
    if was_primary:
        next_img = await db.scalar(select(ErpProductImage).where(
            ErpProductImage.tenant_id == tid,
            ErpProductImage.product_id == product_id)
            .order_by(ErpProductImage.sort_order).limit(1))
        if next_img:
            next_img.is_primary = True
            await catalog_client.update_product(
                tenant_id=tid, product_id=product_id,
                patch={"image_url": next_img.url}, db=db)
        else:
            await catalog_client.update_product(
                tenant_id=tid, product_id=product_id,
                patch={"image_url": ""}, db=db)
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
    await _product_or_404(db, tid, product_id)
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
    await catalog_client.update_product(
        tenant_id=tid, product_id=product_id,
        patch={"image_url": img.url}, db=db)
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
                               draft: bool = Query(False),
                               auth: AuthContext = Depends(_erp_operator),
                               db=Depends(get_db_erp)):
    """规格（SKU）图上传：更新 variant.image_url。"""
    tid = auth.tenant_id
    v = await catalog_client.variant(tenant_id=tid, variant_id=variant_id, db=db)
    key, url = await _put_image(file)
    if not draft:
        await catalog_client.update_variant(
            tenant_id=tid, product_id=v["product_id"], variant_id=variant_id,
            payload={"image_url": url}, db=db)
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
    if product_id:
        q = q.where(ErpInventory.product_id == product_id)
    if warehouse_id:
        q = q.where(ErpInventory.warehouse_id == warehouse_id)
    rows = (await db.scalars(q.order_by(ErpInventory.updated_at.desc()))).all()
    warehouses = {w.id: w for w in
                  (await db.scalars(select(ErpWarehouse).where(
                      ErpWarehouse.tenant_id == tid))).all()}
    catalog_products = await catalog_client.tenant_products(tid, limit=500, db=db)
    if product_id:
        catalog_products = [p for p in catalog_products if p["id"] == product_id]
    product_map = {p["id"]: p for p in catalog_products}
    product_ids = list(product_map)
    variants = (await catalog_client.variants(
        tenant_id=tid, product_ids=product_ids, include_inactive=False, db=db)
        if product_ids else [])
    variant_map = {v["id"]: v for v in variants}
    variants_by_product: dict[str, list[dict]] = {}
    for variant in variants:
        variants_by_product.setdefault(variant["product_id"], []).append(variant)
    allocated = {(r.product_id, r.variant_id or "") for r in rows}
    out = []
    for r in rows:
        p = product_map.get(r.product_id, {})
        variant = variant_map.get(r.variant_id) if r.variant_id else None
        safety = int((variant or p).get("safety_stock", 0))
        out.append({
            "id": r.id, "product_id": r.product_id,
            "product_name": p.get("name", ""),
            "variant_id": r.variant_id, "sku": (variant or {}).get("sku", ""),
            "warehouse": warehouses.get(r.warehouse_id).name
            if r.warehouse_id in warehouses else "",
            "qty": r.qty, "locked_qty": r.locked_qty,
            "available": r.qty - r.locked_qty, "safety_stock": safety,
            "source": "warehouse",
        })
    # Catalog imports and seeded products predate a warehouse allocation.  Show
    # them explicitly as unallocated instead of reporting an empty ERP ledger
    # or silently assigning stock to an arbitrary warehouse.
    if not warehouse_id:
        for p in catalog_products:
            units = variants_by_product.get(p["id"]) or [{**p, "id": "", "sku": ""}]
            for unit in units:
                variant_id = unit["id"] if variants_by_product.get(p["id"]) else ""
                if (p["id"], variant_id) in allocated:
                    continue
                available = int(unit.get("stock", 0))
                locked = int(unit.get("reserved_stock", 0))
                out.append({
                    "id": f"catalog-unallocated:{variant_id or p['id']}",
                    "product_id": p["id"], "product_name": p.get("name", ""),
                    "variant_id": variant_id, "sku": unit.get("sku", ""),
                    "warehouse": "未分仓（商城库存）", "qty": available + locked,
                    "locked_qty": locked, "available": available,
                    "safety_stock": int(unit.get("safety_stock", 0)),
                    "source": "catalog_unallocated",
                })
    needle = (keyword or "").casefold()
    if needle:
        out = [r for r in out if needle in r["product_name"].casefold()
               or needle in r["sku"].casefold()]
    if low_stock_only:
        out = [r for r in out if r["available"] <= r["safety_stock"]]
    total = len(out)
    unallocated_count = sum(1 for r in out if r["source"] == "catalog_unallocated")
    out = out[(page - 1) * page_size:page * page_size]
    return {"total": total, "page": page, "page_size": page_size,
            "unallocated_count": unallocated_count, "items": out}


class MovementIn(BaseModel):
    operation_id: str = Field(default="", max_length=128)
    expected_qty: int | None = Field(default=None, ge=0)
    expected_locked_qty: int | None = Field(default=None, ge=0)
    warehouse_id: str | None = None
    product_id: str
    variant_id: str = ""
    qty: int = Field(ge=0)
    type: Literal["in", "out", "adjust"] = "in"
    reason: str = ""


@router.post("/inventory/movement")
async def stock_movement(body: MovementIn,
                         auth: AuthContext = Depends(_erp_operator),
                         db=Depends(get_db_erp)):
    tid = auth.tenant_id
    from .product_integrity import command_receipt, inventory_snapshot
    receipt, replay = await command_receipt(db, auth, "inventory.movement", body)
    if replay:
        return receipt.after_json
    wid = body.warehouse_id or await _default_warehouse(db, tid)
    await _require_active_warehouse(db, tid, wid)
    snapshot = await inventory_snapshot(db, tid, wid, body.product_id, body.variant_id, lock=True)
    if body.type != "adjust" and body.qty <= 0:
        raise HTTPException(422, "出入库数量必须大于零")
    delta = body.qty if body.type in ("in",) else -body.qty
    if body.type == "adjust":
        if not body.operation_id or body.expected_qty is None or body.expected_locked_qty is None:
            raise HTTPException(422, "盘点需先读取库存快照并提供操作号")
        if (body.expected_qty, body.expected_locked_qty) != (snapshot["qty"], snapshot["locked_qty"]):
            raise HTTPException(409, "库存或占用已变化，请刷新后重新盘点")
        if body.qty < snapshot["locked_qty"]:
            raise HTTPException(409, "实盘库存不能低于订单占用库存")
        delta = body.qty - snapshot["qty"]
    try:
        await atomic_adjust_stock(db, tid, wid, body.product_id,
                                  body.variant_id, delta, body.type,
                                  body.reason, ref_id=body.operation_id, by=auth.user_id)
    except InsufficientStockError as e:
        raise HTTPException(409, str(e))
    if receipt is None:
        record_audit(db, auth, action="inventory.movement",
                     entity_type="product", entity_id=body.product_id,
                     after={"warehouse_id": wid, "variant_id": body.variant_id,
                            "delta": delta, "type": body.type})
    response = {"ok": True, "warehouse_id": wid, "qty": snapshot["qty"] + delta, "delta": delta}
    if receipt is not None:
        receipt.before_json = snapshot
        receipt.after_json = response
    await db.commit()
    return response


@router.get("/inventory/snapshot")
async def get_inventory_snapshot(product_id: str, variant_id: str = "", warehouse_id: str | None = None,
                                 auth: AuthContext = Depends(get_auth), db=Depends(get_db_erp)):
    from .product_integrity import inventory_snapshot
    wid = warehouse_id or await _default_warehouse(db, auth.tenant_id)
    await _require_active_warehouse(db, auth.tenant_id, wid)
    return await inventory_snapshot(db, auth.tenant_id, wid, product_id, variant_id)


class TransferIn(BaseModel):
    operation_id: str = Field(default="", max_length=128)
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
    from .product_integrity import command_receipt, inventory_snapshot
    receipt, replay = await command_receipt(db, auth, "inventory.transfer", body)
    if replay:
        return receipt.after_json
    if body.from_warehouse_id == body.to_warehouse_id:
        raise HTTPException(400, "same warehouse")
    await _require_active_warehouse(db, tid, body.from_warehouse_id)
    await _require_active_warehouse(db, tid, body.to_warehouse_id)
    await inventory_snapshot(db, tid, body.from_warehouse_id, body.product_id, body.variant_id, lock=True)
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
    product = await _product_or_404(db, tid, body.product_id)
    from MAPstore.services.sale_policy import policy
    if policy(product.get('sale_policy')).lot_tracking:
        from MAPstore.services.shop_erp.inventory_integrity import allocate_lot_fifo, finish_lot_allocation
        from MAPstore.backend.domain.d3_inventory_integrity import ErpInventoryLot
        reference = f'lot-transfer:{_uuid.uuid4().hex}'
        parts = await allocate_lot_fifo(db, tenant_id=tid, product_id=body.product_id,
            variant_id=body.variant_id, qty=body.qty, warehouse_id=body.from_warehouse_id, ref_id=reference)
        for part in parts:
            source = await db.get(ErpInventoryLot, part['lot_id'])
            db.add(ErpInventoryLot(tenant_id=tid, product_id=body.product_id, variant_id=body.variant_id,
                warehouse_id=body.to_warehouse_id, lot_no=f'{source.lot_no[:35]}:{_uuid.uuid4().hex[:20]}',
                source_lot_no=source.source_lot_no or source.lot_no, qty=part['qty'], received_qty=part['qty'],
                expires_at=source.expires_at))
        await finish_lot_allocation(db, tenant_id=tid, ref_id=reference, consume=True)
    try:
        await atomic_adjust_stock(db, tid, body.from_warehouse_id,
                                  body.product_id, body.variant_id,
                                  -body.qty, "transfer", body.reason,
                                  by=auth.user_id, ref_id=body.operation_id,
                                  to_warehouse_id=body.to_warehouse_id)
        await atomic_adjust_stock(db, tid, body.to_warehouse_id,
                                  body.product_id, body.variant_id,
                                  body.qty, "transfer", body.reason,
                                  by=auth.user_id, ref_id=body.operation_id)
    except InsufficientStockError as e:
        raise HTTPException(409, str(e))
    if receipt is None:
        record_audit(db, auth, action="inventory.transfer",
                     entity_type="product", entity_id=body.product_id,
                     after={"from_warehouse_id": body.from_warehouse_id,
                            "to_warehouse_id": body.to_warehouse_id,
                            "variant_id": body.variant_id, "qty": body.qty})
    if receipt is not None:
        receipt.after_json = {"ok": True}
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
    result = await catalog_client.low_stock(tenant_id=tid, db=db)
    return {"products": [{"id": p["id"], "name": p.get("name", ""),
                           "stock": p.get("stock", 0),
                           "safety_stock": p.get("safety_stock", 0)}
                          for p in result.get("products", [])],
            "variants": [{"id": v["id"], "sku": v.get("sku", ""),
                           "stock": v.get("stock", 0),
                           "safety_stock": v.get("safety_stock", 0)}
                          for v in result.get("variants", [])]}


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
    sold_p: dict[str, int] = {}
    sold_v: dict[tuple[str, str], int] = {}
    sold_rows = await erp_order_client.sales(tid, since=since, limit=5000, db=db)
    for sale in sold_rows.get("sales", []):
        pid, vid, q = sale.get("product_id", ""), "", sale.get("qty", 0)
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

    prods = await catalog_client.tenant_products(tid, limit=500, db=db)
    variants = await catalog_client.variants(
        tenant_id=tid, product_ids=[p["id"] for p in prods],
        include_inactive=False, db=db)
    var_by_prod: dict[str, list[dict]] = {}
    for v in variants:
        var_by_prod.setdefault(v["product_id"], []).append(v)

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
        pid = p["id"]
        sold = sold_p.get(pid, 0)
        on_order = on_order_p.get(pid, 0)
        vars_ = var_by_prod.get(pid)
        if vars_:
            # 有规格：按规格级给出建议，避免与商品总库存重复计数
            for v in vars_:
                vsold = sold_v.get((pid, v["id"]), 0)
                von = on_order_v.get((pid, v["id"]), 0)
                vel, rp, voo, suggest, urgency = _evaluate(
                    v.get("stock", 0), v.get("safety_stock", 0), vsold, von)
                if suggest <= 0 and v.get("stock", 0) > rp:
                    continue
                items.append({
                    "product_id": pid, "variant_id": v["id"], "sku": v.get("sku", ""),
                    "name": f"{p.get('name', '')} / {v.get('sku', '')}",
                    "stock": v.get("stock", 0), "safety_stock": v.get("safety_stock", 0),
                    "reserved_stock": v.get("reserved_stock", 0),
                    "sold_30d": int(vsold), "velocity_daily": round(vel, 3),
                    "reorder_point": int(rp), "on_order": int(voo),
                    "suggest_qty": int(suggest), "urgency": urgency})
        else:
            vel, rp, ooo, suggest, urgency = _evaluate(
                p.get("stock", 0), p.get("safety_stock", 0), sold, on_order)
            if suggest <= 0 and p.get("stock", 0) > rp:
                continue
            items.append({
                "product_id": pid, "variant_id": "", "sku": "",
                "name": p.get("name", ""), "stock": p.get("stock", 0),
                "reserved_stock": p.get("reserved_stock", 0),
                "safety_stock": p.get("safety_stock", 0), "sold_30d": int(sold),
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
    """把实时补货建议固化为电商自有计划，不直接创建采购单。"""
    data = await purchase_suggestions(auth, db)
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
    await db.commit()
    return {"ok": True, "created": created,
            "suggestions": len(data["suggestions"]),
            "run_id": None}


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
    products = await catalog_client.products_brief(
        [r.product_id for r in rows], db=db)
    names = {pid: getattr(product, "name", "")
             for pid, product in products.items()}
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
    product = await catalog_client.product(
        tenant_id=auth.tenant_id, product_id=plan.product_id, db=db)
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
    currency = (_required_offer_currency(offer.currency) if offer else None)
    po = ErpPurchaseOrder(tenant_id=auth.tenant_id, po_no=_po_no(_now()),
                          supplier_id=supplier_id,
                          supplier_offer_id=offer.id if offer else "",
                          total_cents=unit * qty, currency=currency)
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
    currency: str | None = None
    items: list[PurchaseItemCreate] = Field(default_factory=list)

    _normalize_currency = field_validator("currency", mode="before")(
        _canonical_currency)


class PurchaseReconcileIn(BaseModel):
    invoice_no: str = Field(min_length=1, max_length=128)
    invoice_amount_cents: int = Field(ge=0)
    currency: str | None = None
    note: str = ""

    _normalize_currency = field_validator("currency", mode="before")(
        _canonical_currency)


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
        "currency": o.currency,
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
    products = await catalog_client.products_brief(
        [i.product_id for i in items], db=db)
    names = {pid: getattr(product, "name", "")
             for pid, product in products.items()}
    return {"order": {
        "id": po.id, "po_no": po.po_no, "supplier_id": po.supplier_id,
        "supplier_name": supplier.name if supplier else "",
        "status": po.status, "total_cents": po.total_cents,
        "currency": po.currency,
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
    currency = body.currency or po.currency
    if not currency:
        raise HTTPException(422, "purchase order currency is required")
    if po.currency and body.currency and po.currency != body.currency:
        raise HTTPException(
            409, "invoice currency must match purchase order currency")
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
        invoice_no=body.invoice_no, currency=currency,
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
            "currency": row.currency,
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
    products = {p.get("id"): p for p in await catalog_client.tenant_products(
        tid, limit=500, db=db) if p.get("id") in product_ids}
    missing = product_ids - products.keys()
    if missing:
        raise HTTPException(404, "product not found")
    variant_ids = {item.variant_id for item in body.items if item.variant_id}
    if variant_ids:
        variants = {v.get("id"): v for v in await catalog_client.variants(
            tenant_id=tid, product_ids=list(product_ids), db=db)
                    if v.get("id") in variant_ids}
        for item in body.items:
            if item.variant_id and (
                    item.variant_id not in variants or
                    variants[item.variant_id].get("product_id") != item.product_id):
                raise HTTPException(400, "variant does not belong to product")
    offer_id = ""
    po_currency = body.currency
    if body.supplier_offer_id:
        offer = await db.scalar(select(ErpSupplierOffer).where(
            ErpSupplierOffer.tenant_id == tid,
            ErpSupplierOffer.id == body.supplier_offer_id,
            ErpSupplierOffer.status == "active"))
        if not offer:
            raise HTTPException(404, "supplier offer not found")
        offer_id = offer.id
        offer_currency = _required_offer_currency(offer.currency)
        if po_currency and offer_currency and po_currency != offer_currency:
            raise HTTPException(
                409, "purchase order currency must match supplier offer currency")
        po_currency = po_currency or offer_currency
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
                          total_cents=total, currency=po_currency)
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
                        "total_cents": total, "currency": po.currency})
    await db.commit()
    return {"ok": True, "po_no": po.po_no, "id": po.id,
            "currency": po.currency}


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
            # One purchase order can be received in several batches.  The
            # cumulative accepted position distinguishes those legitimate
            # movements while still giving a replay of the same position a
            # stable stock idempotency key.
            receipt_position = int(it.received_qty or 0)
            await atomic_adjust_stock(
                db, tid, wid, it.product_id, it.variant_id, receive_qty,
                "purchase_in", "采购收货",
                ref_id=f"{po.po_no}:{it.id}:{receipt_position}",
                by=auth.user_id)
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
        product = await catalog_client.create_product({
            "tenant_id": tid, "name": parsed["name"][:255],
            "description": parsed.get("description", "")[:2000] or "",
            "price_cents": int(parsed.get("price_cents", 0) or 0),
            "currency": parsed.get("currency", "USD"),
            "image_url": (parsed.get("images") or [""])[0][:512],
            "active": False, "operation_id": f"collection:{task.id}"}, db=db)
        product_id = product.get("id", "")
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
    src_rows = await catalog_client.tenant_products(tid, limit=500, db=db)
    src_map = {p.get("id"): p for p in src_rows
               if p.get("id") in set(body.source_product_ids)}
    if body.target_category_id:
        cat = next((c for c in await catalog_client.categories(tid, db=db)
                    if c.get("id") == body.target_category_id), None)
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
            np = await catalog_client.create_product({
                "tenant_id": tid, "name": p.get("name", ""),
                "description": p.get("description", ""),
                "names": p.get("names", {}), "image_url": p.get("image_url", ""),
                "price_cents": p.get("price_cents", 0),
                "currency": p.get("currency", "USD"), "stock": 0,
                "safety_stock": p.get("safety_stock", 0),
                "weight_g": p.get("weight_g", 0),
                "option_names": p.get("option_names", []),
                "category_id": body.target_category_id, "active": False,
                "operation_id": f"migration:{task.id}:{pid}"}, db=db)
            # Catalog's canonical create endpoint returns {"product": dto}.
            # Accept a flat DTO too for compatible service versions.
            new_id = (np.get("product") or np).get("id", "")
            if not new_id:
                raise RuntimeError("catalog create returned no product id")
            created_ids.append(new_id)
            # 复制规格
            for v in await catalog_client.variants(tenant_id=tid,
                                                    product_ids=[pid], db=db):
                await catalog_client.create_variant(
                    tenant_id=tid, product_id=new_id,
                    payload={"sku": v.get("sku", ""), "options": v.get("options", {}),
                             "price_cents": v.get("price_cents", 0), "stock": 0,
                             "safety_stock": v.get("safety_stock", 0),
                             "weight_g": v.get("weight_g", 0),
                             "image_url": v.get("image_url", ""), "active": False}, db=db)
            migrated += 1
        task.status = "succeeded"
        task.migrated_count = migrated
        task.result_json = {"created_product_ids": created_ids}
        await db.commit()
    except Exception as e:  # noqa: BLE001 —— 整体回滚，失败任务可见
        log.exception("migration failed")
        await db.rollback()
        # Catalog writes have their own transaction.  Compensate each already
        # created projection through its owner RPC; an ERP rollback alone
        # cannot undo another service's committed data.
        for product_id in reversed(created_ids):
            if not product_id:
                continue
            try:
                await catalog_client.delete_product(
                    tenant_id=tid, product_id=product_id, db=db)
            except Exception:  # noqa: BLE001 - failure remains visible in task
                log.exception("migration compensation failed product=%s", product_id)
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
    p = await catalog_client.product(tenant_id=tid, product_id=body.product_id, db=db)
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
            if p.get("category_id"):
                cat = next((c for c in await catalog_client.categories(tid, db=db)
                            if c.get("id") == p.get("category_id")), None)
                cat_name = cat.get("name", "") if cat else ""
            # Agent 逐语种生成 listing 文案；每语种失败用商品名兜底
            langs = list(dict.fromkeys(body.languages or [body.lang]))
            texts: dict = {}
            names_out: dict = dict(p.get("names") or {})
            desc_out: dict = dict(p.get("descriptions") or {})
            for lg in langs:
                ai_text = await erp_ai.generate_listing_text(
                    tid, db, p.get("name", ""), cat_name,
                    {"price": p.get("price_cents", 0), "stock": p.get("stock", 0)}, lang=lg)
                title = (ai_text.get("title") if ai_text and
                         ai_text.get("title") else p.get("name", ""))
                bullets = ai_text.get("bullets", []) if ai_text else []
                texts[lg] = {"title": title, "bullets": bullets}
                names_out[lg] = title
                if bullets:
                    desc_out[lg] = "\n".join(f"• {b}" for b in bullets)
            task.result_json = texts
            # 真正上货：写回自有 shop 商品库（多语言标题/卖点 + 上架）
            patch = {"names": names_out, "descriptions": desc_out, "active": True}
            # 上架前置校验：缺售价/分类不允许上架
            _validate_listing_ready(name=p.get("name", ""),
                                    price_cents=p.get("price_cents", 0),
                                    category_id=p.get("category_id", ""), active=True)
            await catalog_client.update_product(tenant_id=tid,
                                                product_id=body.product_id,
                                                patch=patch,
                                                operation_id=f"listing:{task.id}", db=db)
            task.status = "succeeded"
            task.completed_at = _now()
            listing.status = "published"
            listing.last_synced_at = _now()
        elif body.action == "unpublish":
            await catalog_client.update_product(tenant_id=tid,
                                                product_id=body.product_id,
                                                patch={"active": False},
                                                operation_id=f"listing:{task.id}", db=db)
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
    rows = await erp_order_client.tenant_orders(tid, limit=500, db=db_service)
    return [row for row in rows
            if not row.get("is_test")
            and row.get("status") in order_contract.SHIPPABLE_STATUSES]


@router.get("/fulfillment/orders")
async def fulfillment_orders(auth: AuthContext = Depends(get_auth),
                             db=Depends(get_db_erp)):
    """待打单订单列表（本商户店铺的 paid 订单）。"""
    async with session_for(ERP) as s:
        orders = await _merchant_orders(s, auth.tenant_id)
        by_order = {o["id"]: [{
            "product_name": i.get("product_name", ""),
            "qty": i.get("qty", 0),
            "variant_label": i.get("variant_label", ""),
            "unit_price_cents": i.get("unit_price_cents", 0),
        } for i in (await erp_order_client.order_detail(
            o["id"], auth.tenant_id, db=s)).get("items", [])]
                    for o in orders}
    return {"orders": [{
        "id": o["id"], "order_no": o["order_no"], "status": o["status"],
        "total_cents": o.get("total_cents", 0), "currency": o.get("currency", "USD"),
        "address": o.get("address", {}), "created_at": o.get("created_at"),
        "items": by_order.get(o["id"], [])} for o in orders]}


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
    sandbox: bool = False              # 显式测试建单，默认生产列表仍排除测试订单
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
                     "warehouse_id": "", "routing_rule_id": "",
                     "lines": list(it.get("lines") or [])}
                    for it in body.items]
    else:
        items_in = [{"order_id": oid, "carrier": body.carrier,
                     "warehouse_id": "", "routing_rule_id": "", "lines": []}
                    for oid in body.order_ids]
    items_in = [it for it in items_in if it["order_id"]]
    if not items_in:
        raise HTTPException(400, "empty orders")
    order_ids_in = [it["order_id"] for it in items_in]
    if len(set(order_ids_in)) != len(order_ids_in):
        raise HTTPException(400, "duplicate orders")
    async with session_for(ERP) as s:
        orders = await _merchant_orders(s, auth.tenant_id)
        valid = {o["id"]: o for o in orders if o["id"] in order_ids_in}
        if body.sandbox:
            from MAPstore.services.shop_erp.sandbox_fulfillment import require_sandbox_booking
            valid = {}
            for item in items_in:
                detail = await erp_order_client.order_detail(
                    item["order_id"], auth.tenant_id, db=s)
                carrier = await s.scalar(select(ErpCarrier).where(
                    ErpCarrier.tenant_id == auth.tenant_id,
                    ErpCarrier.id == item["carrier"]))
                require_sandbox_booking(detail, carrier)
                if detail.get("status") in order_contract.SHIPPABLE_STATUSES:
                    valid[item["order_id"]] = detail
        missing = [i for i in order_ids_in if i not in valid]
        if missing:
            raise HTTPException(400, f"orders not shippable: {missing}")
        existing = (await s.scalars(select(ErpFulfillmentItem).where(
            ErpFulfillmentItem.tenant_id == auth.tenant_id,
            ErpFulfillmentItem.order_id.in_(order_ids_in),
            # A YunExpress ``booking_failed`` row can represent an uncertain
            # remote create.  It remains owned by this batch until recovery or
            # cancellation; opening a second batch would risk a duplicate
            # provider order for the same customer delivery.
            ErpFulfillmentItem.status.in_([
                "pending", "printed", "booked", "booking_failed", "shipping"])))).all()
        open_lines: dict[str, set] = {}
        for row in existing:
            open_lines.setdefault(row.order_id, set()).add(
                row.order_item_id or "")
        for it in items_in:
            if _batch_lines_conflict(open_lines.get(it["order_id"], set()),
                                     it["lines"]):
                raise HTTPException(409, "order already in a batch")
        # 物流/分仓规则只在建批次时求值并把结果固化到批次行。人工传入的
        # carrier 优先；规则仍可补 warehouse。规则之后被编辑不会改变已打印
        # 批次，符合仓库作业的可追溯性要求。
        rules = await active_fulfillment_rules(s, auth.tenant_id)
        rule_assignments: list[dict] = []
        if rules:
            for it in items_in:
                detail = await erp_order_client.order_detail(
                    it["order_id"], auth.tenant_id, db=s)
                matched = first_matching_rule(detail, rules)
                if matched is None:
                    continue
                selected_carrier = None
                carrier_selection = None
                if matched.carrier_id:
                    candidate_ids = [matched.carrier_id,
                                     *(matched.fallback_carrier_ids or [])]
                    candidate_rows = (await s.scalars(select(ErpCarrier).where(
                        ErpCarrier.tenant_id == auth.tenant_id,
                        ErpCarrier.id.in_(candidate_ids)))).all()
                    carrier_selection = select_carrier(
                        candidate_rows, primary_id=matched.carrier_id,
                        fallback_ids=matched.fallback_carrier_ids or [],
                        country=destination_country(detail), shipping_flags=order_shipping_flags(detail))
                    selected_carrier = carrier_selection.selected
                    if selected_carrier is None:
                        destination = destination_country(detail) or "unknown"
                        raise HTTPException(
                            409, f"fulfillment rule {matched.name} has no "
                                 f"eligible carrier for destination {destination}")
                if matched.warehouse_id:
                    warehouse_exists = await s.scalar(select(ErpWarehouse.id).where(
                        ErpWarehouse.tenant_id == auth.tenant_id,
                        ErpWarehouse.id == matched.warehouse_id,
                        ErpWarehouse.active.is_(True)))
                    if warehouse_exists is None:
                        raise HTTPException(
                            409, f"fulfillment rule {matched.name} references "
                                 "an inactive warehouse")
                applied_carrier = ""
                if not it["carrier"] and selected_carrier is not None:
                    it["carrier"] = selected_carrier.id
                    applied_carrier = selected_carrier.id
                if matched.warehouse_id:
                    it["warehouse_id"] = matched.warehouse_id
                if applied_carrier or matched.warehouse_id:
                    it["routing_rule_id"] = matched.id
                    rule_assignments.append({
                        "order_id": it["order_id"], "rule_id": matched.id,
                        "carrier_id": applied_carrier,
                        "fallback_used": bool(carrier_selection
                                              and carrier_selection.fallback_used),
                        "carrier_attempts": (
                            carrier_selection.as_dict()["attempts"]
                            if carrier_selection is not None else []),
                        "warehouse_id": matched.warehouse_id or "",
                    })
        from MAPstore.services.shop_erp.sale_fulfillment import validate_fulfillment_goods
        for it in items_in:
            detail = await erp_order_client.order_detail(it["order_id"], auth.tenant_id, db=s)
            await validate_fulfillment_goods(s, auth.tenant_id, detail, it["carrier"],
                {line.get("order_item_id") for line in it["lines"]} or None)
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
                    order_id=oid, order_no=valid[oid]["order_no"],
                    carrier=it["carrier"],
                    routing_rule_id=it["routing_rule_id"],
                    warehouse_id=it["warehouse_id"],
                    order_item_id=spec["order_item_id"], qty=spec["qty"]))
        record_audit(s, auth, action="fulfillment_batch.created",
                     entity_type="fulfillment_batch", entity_id=batch.id,
                     after={"order_count": len(order_ids_in),
                            "mixed_carrier": batch_carrier == "__mixed__",
                            "rule_assignments": rule_assignments})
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
    api_type: str = "manual"       # manual/17track/4px/yuntu/sf/...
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


class Track17CarrierSyncIn(BaseModel):
    provider_codes: list[int] = Field(min_length=1, max_length=50)

    @field_validator("provider_codes")
    @classmethod
    def _valid_provider_codes(cls, value: list[int]) -> list[int]:
        if any(code <= 0 for code in value):
            raise ValueError("provider_codes must be positive")
        return list(dict.fromkeys(value))


def _track17_provider_code(carrier: ErpCarrier) -> int | None:
    prefix = "17track:"
    if carrier.code.lower().startswith(prefix):
        value = carrier.code[len(prefix):]
        if value.isdigit() and int(value) > 0:
            return int(value)
    try:
        config = json.loads(carrier.config or "{}")
        value = int(config.get("provider_code"))
        return value if value > 0 else None
    except (TypeError, ValueError, json.JSONDecodeError):
        return None


async def _track17_catalog_or_503() -> list[dict]:
    try:
        return await fetch_track17_carrier_catalog()
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("17TRACK carrier catalog unavailable: %s", exc)
        raise HTTPException(
            503, "17TRACK carrier catalog is temporarily unavailable") from exc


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
        "config": c.config,
        "provider_code": _track17_provider_code(c)} for c in rows]}


@router.get("/carriers/availability")
async def carrier_availability(
        country: str = Query("", max_length=2),
        auth: AuthContext = Depends(get_auth),
        db=Depends(get_db_erp)):
    """Expose a secret-free operational view used by route configuration.

    A carrier with ``auto_book`` is eligible only when its service product and
    process-scoped credentials are configured. Manual/17TRACK records remain
    visible but cannot be mistaken for an API label-purchase connection.
    """
    destination = country.strip().upper()
    if destination and (len(destination) != 2 or not destination.isalpha()):
        raise HTTPException(422, "country must be ISO-3166 alpha-2")
    rows = (await db.scalars(select(ErpCarrier).where(
        ErpCarrier.tenant_id == auth.tenant_id).order_by(
            ErpCarrier.sort_order, ErpCarrier.created_at, ErpCarrier.id))).all()
    return {"country": destination,
            "carriers": [carrier_readiness(row, destination).as_dict()
                         for row in rows]}


@router.get("/carriers/17track/catalog")
async def track17_carrier_catalog(
        q: str = Query("", max_length=80),
        country: str = Query("", max_length=2),
        limit: int = Query(100, ge=1, le=200),
        _auth: AuthContext = Depends(get_auth)):
    rows = await _track17_catalog_or_503()
    needle = q.strip().casefold()
    country_iso = country.strip().upper()
    filtered = [row for row in rows
                if (not needle or needle in row["name"].casefold()
                    or needle in row["name_en"].casefold()
                    or needle in str(row["provider_code"]))
                and (not country_iso
                     or row["country_iso"] == country_iso)]
    return {"source": TRACK17_CARRIER_CATALOG_URL,
            "total": len(filtered), "carriers": filtered[:limit]}


@router.post("/carriers/17track/sync")
async def sync_track17_carriers(
        body: Track17CarrierSyncIn,
        auth: AuthContext = Depends(_erp_operator),
        db=Depends(get_db_erp)):
    catalog = {row["provider_code"]: row
               for row in await _track17_catalog_or_503()}
    selected = [catalog[code] for code in body.provider_codes
                if code in catalog]
    missing = [code for code in body.provider_codes if code not in catalog]
    codes = [f"17track:{row['provider_code']}" for row in selected]
    existing = {row.code: row for row in (await db.scalars(
        select(ErpCarrier).where(
            ErpCarrier.tenant_id == auth.tenant_id,
            ErpCarrier.code.in_(codes)))).all()} if codes else {}
    max_sort = int(await db.scalar(select(func.max(ErpCarrier.sort_order)).where(
        ErpCarrier.tenant_id == auth.tenant_id)) or 0)
    created = 0
    updated = 0
    tracking_url = "https://t.17track.net/zh-cn#nums={tracking}"
    for index, item in enumerate(selected, start=1):
        code = f"17track:{item['provider_code']}"
        config = json.dumps({
            "source": "17track_catalog",
            "provider_code": item["provider_code"],
            "name_en": item["name_en"],
            "country_iso": item["country_iso"],
            "homepage": item["homepage"],
        }, ensure_ascii=False, sort_keys=True)
        carrier = existing.get(code)
        if carrier is None:
            carrier = ErpCarrier(
                tenant_id=auth.tenant_id, code=code, name=item["name"],
                type="express", api_type="17track",
                tracking_url=tracking_url, is_active=True,
                sort_order=max_sort + index, config=config)
            db.add(carrier)
            created += 1
        else:
            carrier.name = item["name"]
            carrier.api_type = "17track"
            carrier.tracking_url = tracking_url
            carrier.config = config
            carrier.updated_at = _now()
            updated += 1
    record_audit(
        db, auth, action="carrier.track17_synced",
        entity_type="carrier_catalog", entity_id="17track",
        after={"created": created, "updated": updated,
               "missing": missing, "selected": len(body.provider_codes)})
    await db.commit()
    return {"ok": True, "created": created, "updated": updated,
            "missing": missing, "total": created + updated}


@router.get("/logistics/shipments")
async def logistics_shipments(
        status: str = Query("", max_length=32),
        q: str = Query("", max_length=128),
        limit: int = Query(200, ge=1, le=500),
        auth: AuthContext = Depends(get_auth)):
    """Tenant-scoped shipment monitor backed exclusively by Order RPC."""
    return await erp_order_client.list_shipments(
        auth.tenant_id, status=status.strip(), q=q.strip(), limit=limit)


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
        ErpFulfillmentItem.status.in_([
            "pending", "printed", "booked", "booking_failed", "shipping"])).limit(1))
    if used:
        raise HTTPException(409, "carrier in use by pending batches")
    await db.delete(c)
    record_audit(db, auth, action="carrier.deleted",
                 entity_type="carrier", entity_id=carrier_id, after={})
    await db.commit()
    return {"ok": True}


def _fulfillment_booking_summary(
        items: list[ErpFulfillmentItem]) -> dict[str, int | str]:
    """Expose booking evidence by order without leaking provider payloads.

    ``booking_partial`` is a label-acquisition state, distinct from the
    shipment saga's ``partial``.  Aggregating by order avoids overstating a
    line-split order as multiple successful carrier bookings.
    """
    states: dict[str, list[str]] = {}
    for item in items:
        state = "pending"
        if item.status == "booking_failed":
            state = "failed"
        elif item.status == "booked":
            state = ("succeeded" if str(item.tracking_no or "").strip()
                     else "failed")
        elif str(item.tracking_no or "").strip():
            # Preserve legacy/manual tracking display for batches created
            # before explicit YunExpress booking states existed.
            state = "succeeded"
        states.setdefault(str(item.order_id or ""), []).append(state)

    order_states: list[str] = []
    for line_states in states.values():
        if "failed" in line_states:
            order_states.append("failed")
        elif line_states and all(v == "succeeded" for v in line_states):
            order_states.append("succeeded")
        else:
            order_states.append("pending")
    booked = sum(v == "succeeded" for v in order_states)
    failed = sum(v == "failed" for v in order_states)
    pending = max(0, len(order_states) - booked - failed)
    if booked and (failed or pending):
        status = "partial"
    elif booked:
        status = "succeeded"
    elif failed:
        status = "failed"
    else:
        status = "pending"
    return {"booking_status": status, "booked": booked,
            "failed": failed, "pending": pending}


@router.get("/fulfillment/batches")
async def list_fulfillment_batches(auth: AuthContext = Depends(get_auth),
                                   db=Depends(get_db_erp)):
    rows = (await db.scalars(select(ErpFulfillmentBatch).where(
        ErpFulfillmentBatch.tenant_id == auth.tenant_id)
        .order_by(ErpFulfillmentBatch.created_at.desc()).limit(100))).all()
    carriers = {c.id: c.name for c in (await db.scalars(select(ErpCarrier).where(
        ErpCarrier.tenant_id == auth.tenant_id))).all()}
    batch_items = (await db.scalars(select(ErpFulfillmentItem).where(
        ErpFulfillmentItem.tenant_id == auth.tenant_id,
        ErpFulfillmentItem.batch_id.in_([b.id for b in rows])))).all() if rows else []
    items_by_batch: dict[str, list] = {}
    for item in batch_items:
        items_by_batch.setdefault(item.batch_id, []).append(item)

    batches = []
    for batch in rows:
        summary = _fulfillment_booking_summary(items_by_batch.get(batch.id, []))
        batches.append({
            "id": batch.id, "name": batch.name, "carrier": batch.carrier,
            "carrier_name": ("多家" if batch.carrier == "__mixed__"
                             else carriers.get(batch.carrier,
                                               batch.carrier or "—")),
            "status": batch.status,
            "booking_status": summary["booking_status"],
            "booked_count": summary["booked"],
            "booking_failed_count": summary["failed"],
            "booking_pending_count": summary["pending"],
            "label_ready": False,
            "tracking_status": "",
            "order_count": batch.order_count, "print_count": batch.print_count,
            "created_at": batch.created_at.isoformat(),
        })
    return {"batches": batches}


@router.get("/fulfillment/batches/{batch_id}")
async def fulfillment_batch_detail(batch_id: str,
                                   auth: AuthContext = Depends(get_auth),
                                   db=Depends(get_db_erp)):
    tid = auth.tenant_id
    b = await db.scalar(select(ErpFulfillmentBatch).where(
        ErpFulfillmentBatch.tenant_id == tid,
        ErpFulfillmentBatch.id == batch_id).with_for_update())
    if not b:
        raise HTTPException(404, "batch not found")
    items = (await db.scalars(select(ErpFulfillmentItem).where(
        ErpFulfillmentItem.tenant_id == tid,
        ErpFulfillmentItem.batch_id == batch_id))).all()
    booking_summary = _fulfillment_booking_summary(items)
    carrier_rows = (await db.scalars(select(ErpCarrier).where(
        ErpCarrier.tenant_id == tid))).all()
    carriers = {c.id: c.name for c in carrier_rows}
    carrier_types = {key: _api_type(c) for c in carrier_rows
                     for key in (c.id, c.code)}
    async with session_for(ERP) as s:
        order_details = {
            i.order_id: await erp_order_client.order_detail(
                i.order_id, tid, db=s) for i in items}
        orders = {order_id: detail for order_id, detail in order_details.items()}
        order_items = {order_id: [{
            "product_name": oi.get("product_name", ""),
            "qty": oi.get("qty", 0), "variant_label": oi.get("variant_label", ""),
            "variant_sku": oi.get("variant_sku", ""),
            "product_id": oi.get("product_id", ""),
            "variant_id": oi.get("variant_id", ""),
        } for oi in detail.get("items", [])]
                      for order_id, detail in order_details.items()}
    detail = []
    for i in items:
        o = orders.get(i.order_id) or {}
        provider_status = {
            "booking_status": (
                "failed" if i.status == "booking_failed"
                else "failed" if i.status == "booked"
                and not str(i.tracking_no or "").strip()
                else "succeeded" if str(i.tracking_no or "").strip()
                else "pending"),
            "label_url": None, "label_ready": False,
            "tracking_status": "", "tracking_events": [],
        }
        if i.tracking_no and carrier_types.get(i.carrier) == "yunexpress":
            try:
                provider_status = await yunexpress_shipment_status(
                    i.tracking_no)
            except Exception:  # noqa: BLE001 - status enrichment is optional
                log.warning("YunExpress status enrichment failed", exc_info=True)
        detail.append({
            "order_id": i.order_id, "order_no": i.order_no,
            "status": i.status, "tracking_no": i.tracking_no,
            "carrier": i.carrier,
            "carrier_name": carriers.get(i.carrier, i.carrier or "—"),
            "routing_rule_id": i.routing_rule_id or "",
            "warehouse_id": i.warehouse_id or "",
            **provider_status,
            "address": o.get("address", {}),
            "items": order_items.get(i.order_id, []),
            "total_cents": o.get("total_cents", 0),
        })
    return {"batch": {"id": b.id, "name": b.name, "carrier": b.carrier,
                      "carrier_name": ("多家" if b.carrier == "__mixed__"
                                       else carriers.get(b.carrier, b.carrier or "—")),
                      "status": b.status, "order_count": b.order_count,
                      "print_count": b.print_count,
                      "booking_status": booking_summary["booking_status"],
                      "booked_count": booking_summary["booked"],
                      "booking_failed_count": booking_summary["failed"],
                      "booking_pending_count": booking_summary["pending"]},
            "orders": detail}


@router.post("/fulfillment/batches/{batch_id}/cancel")
async def cancel_fulfillment_batch(batch_id: str,
                                    auth: AuthContext = Depends(_erp_operator),
                                   db=Depends(get_db_erp)):
    """Cancel a batch without discarding uncertain remote carrier state.

    A YunExpress booking intent is committed before provider I/O.  Even when
    its local tracking number is still empty, the remote create may have
    succeeded just before a crash.  Such intents are cancelled remotely using
    their stable Order number and retained as audit/recovery rows.
    """
    tid = auth.tenant_id
    b = await db.scalar(select(ErpFulfillmentBatch).where(
        ErpFulfillmentBatch.tenant_id == tid,
        ErpFulfillmentBatch.id == batch_id).with_for_update())
    if not b:
        raise HTTPException(404, "batch not found")
    if b.status == "cancelled":
        return {"ok": True, "status": "cancelled", "idempotent": True}
    if b.status == "shipped":
        raise HTTPException(400, "已发货批次不可取消")
    items = (await db.scalars(select(ErpFulfillmentItem).where(
        ErpFulfillmentItem.tenant_id == tid,
        ErpFulfillmentItem.batch_id == batch_id))).all()
    # Once any local Order shipment has been queued or confirmed, the carrier
    # label is no longer merely a booking.  Do not call a remote cancellation
    # afterward: that would leave a shopper-facing shipment whose waybill was
    # silently voided.  Partial batches have exactly this mixed state.
    if (b.status in {"processing", "partial"}
            or any(i.status in {"shipping", "shipped"} for i in items)):
        raise HTTPException(409, "发货处理中或已部分发货，不能取消批次")
    sagas = (await db.scalars(select(ErpFulfillmentSaga).where(
        ErpFulfillmentSaga.tenant_id == tid,
        ErpFulfillmentSaga.batch_id == batch_id).with_for_update())).all()

    carrier_rows = (await db.scalars(select(ErpCarrier).where(
        ErpCarrier.tenant_id == tid))).all()
    carrier_by_ref = {ref: carrier for carrier in carrier_rows
                      for ref in (str(carrier.id), str(carrier.code)) if ref}
    item_carrier = {row.order_id: str(row.carrier or "") for row in items}
    remote_risk_statuses = {
        "booking", "booking_failed", "booking_succeeded", "cancel_pending",
        "cancel_failed",
    }
    cancelled_remote = 0
    for saga in sagas:
        if saga.status == "cancelled":
            continue
        remote_risk = bool(saga.tracking_no) or saga.status in remote_risk_statuses
        if not remote_risk:
            saga.status = "cancelled"
            saga.locked_at = None
            saga.last_error = ""
            continue
        carrier_ref = str(saga.carrier or item_carrier.get(saga.order_id) or "")
        carrier_row = carrier_by_ref.get(carrier_ref)
        api_type = (_api_type(carrier_row) if carrier_row is not None
                    else carrier_ref.strip().lower())
        if api_type not in {"yunexpress", "yuntu"}:
            saga.status = "cancel_review"
            saga.locked_at = None
            saga.last_error = "remote cancellation requires operator confirmation"
            b.status = "cancel_review"
            b.updated_at = _now()
            await db.commit()
            raise HTTPException(
                409, "carrier cancellation is not automated; remote state was retained")

        detail = await erp_order_client.order_detail(
            saga.order_id, tid, db=db)
        customer_order_number = str(
            detail.get("order_no") or saga.order_id or "").strip()
        saga.status = "cancel_pending"
        saga.locked_at = None
        saga.last_error = ""
        b.status = "cancel_pending"
        b.updated_at = _now()
        await db.commit()
        try:
            await cancel_yunexpress_waybill(
                customer_order_number, reason="ERP fulfillment batch cancelled")
        except Exception as exc:  # noqa: BLE001 - provider detail stays private
            saga.status = "cancel_failed"
            saga.last_error = "YunExpress cancellation was not confirmed"
            b.status = "cancel_failed"
            b.updated_at = _now()
            await db.commit()
            raise HTTPException(
                503, "YunExpress cancellation unavailable; batch state retained") from exc
        saga.status = "cancelled"
        saga.last_error = ""
        await db.commit()
        cancelled_remote += 1

    # Retain rows for audit/recovery, but remove them from the open-batch
    # conflict set so the paid Order can be selected into a new batch.
    for i in items:
        i.status = "cancelled"
        i.shipped_at = None
    b.status = "cancelled"
    b.updated_at = _now()
    record_audit(db, auth, action="fulfillment_batch.cancelled",
                 entity_type="fulfillment_batch", entity_id=batch_id,
                 after={"order_count": len(items),
                        "remote_cancelled": cancelled_remote,
                        "retained_sagas": len(sagas)})
    await db.commit()
    return {"ok": True, "status": "cancelled",
            "remote_cancelled": cancelled_remote,
            "retained_sagas": len(sagas)}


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
    """Queue a durable cross-database shipment saga.

    The intent is committed in ERP before any Order RPC.  A best-effort worker
    tick keeps the historical synchronous UX when both services are healthy;
    retries always resume from the committed saga markers.
    """
    tid = auth.tenant_id
    batch = await db.scalar(select(ErpFulfillmentBatch).where(
        ErpFulfillmentBatch.tenant_id == tid,
        ErpFulfillmentBatch.id == batch_id))
    if not batch:
        raise HTTPException(404, "batch not found")
    # A partly booked YunExpress batch has at least one real, still-cancellable
    # label and at least one unresolved provider write.  Do not turn only the
    # successful subset into a shopper-facing shipment: retry/recover every
    # booking or cancel the batch first.
    if batch.status in {"booking_partial", "booking_failed"}:
        raise HTTPException(
            409, "YunExpress booking requires recovery or cancellation before handover")
    items = (await db.scalars(select(ErpFulfillmentItem).where(
        ErpFulfillmentItem.tenant_id == tid,
        ErpFulfillmentItem.batch_id == batch_id,
        ErpFulfillmentItem.status.in_(["pending", "printed", "booked", "shipping"]))
        .with_for_update())).all()
    if not items:
        if batch.status == "shipped":
            return {"ok": True, "status": "shipped", "shipped": batch.order_count,
                    "queued": 0, "skipped": []}
        raise HTTPException(400, "no pending items")
    now = _now()
    skipped: list[str] = []
    by_order: dict[str, list] = {}
    for item in items:
        by_order.setdefault(item.order_id, []).append(item)

    for order_id, fitems in by_order.items():
        detail = await erp_order_client.order_detail(order_id, tid, db=db)
        if detail.get("is_test"):
            raise HTTPException(409, "sandbox orders cannot trigger physical stock handover")
        parcel = body.tracking.get(order_id) or ShipParcelIn()
        requested = list(parcel.items)
        if not requested:
            requested = [
                ShipLineIn(order_item_id=f.order_item_id, qty=int(f.qty or 0))
                for f in fitems if f.order_item_id and int(f.qty or 0) > 0
            ]
        if not requested:
            requested = [
                ShipLineIn(
                    order_item_id=line["id"],
                    qty=max(0, int(line.get("qty", 0))
                           - int(line.get("shipped_qty", 0))
                           - int(line.get("cancelled_qty", 0))),
                )
                for line in detail.get("items", [])
                if (line.get("sale_snapshot") or {}).get("kind") not in {"digital", "subscription"}
                and int(line.get("qty", 0))
                > int(line.get("shipped_qty", 0)) + int(line.get("cancelled_qty", 0))
            ]
        requested = [line for line in requested if line.qty > 0]
        if not requested:
            skipped.append(detail.get("order_no", order_id))
            continue
        carrier = await resolve_carrier_code(
            db, tid, fitems[0].carrier or parcel.carrier or batch.carrier)
        from MAPstore.services.shop_erp.sale_fulfillment import validate_fulfillment_goods
        await validate_fulfillment_goods(db, tid, detail, fitems[0].carrier or parcel.carrier or batch.carrier,
            {line.order_item_id for line in requested})
        tracking_no = parcel.tracking_no.strip()
        booked_items = [item for item in fitems if item.status == "booked"]
        # Receipt evidence is authoritative even if a carrier master record
        # was later deleted or edited.  Looking it up before branching on the
        # current carrier mapping prevents a booked YunExpress label from
        # falling back to a mutable manual-tracking path.
        booked_receipt = None
        if booked_items:
            booked_receipt = await db.scalar(select(
                ErpYunExpressBookingReceipt).where(
                    ErpYunExpressBookingReceipt.tenant_id == tid,
                    ErpYunExpressBookingReceipt.batch_id == batch_id,
                    ErpYunExpressBookingReceipt.order_id == order_id,
                ).with_for_update())
        if (booked_receipt is not None
                and booked_receipt.provider == "yunexpress"):
            # A YunExpress label has already been accepted by the provider.
            # The operator may omit the tracking field on explicit handover,
            # but may never replace the immutable provider-issued number with
            # a body value.  This protects both the Order shipment and the
            # receipt-to-shipment evidence chain.
            if carrier != "yunexpress":
                raise HTTPException(
                    409, "YunExpress booking evidence conflicts with carrier mapping")
            if len(booked_items) != len(fitems):
                raise HTTPException(
                    409, "mixed booked and unbooked YunExpress items require batch reconciliation")
            expected_numbers = {
                str(item.tracking_no or "").strip() for item in booked_items
            }
            if len(expected_numbers) != 1 or not next(iter(expected_numbers)):
                raise HTTPException(
                    409, "booked YunExpress items have inconsistent tracking evidence")
            expected_tracking = next(iter(expected_numbers))
            if booked_receipt.tracking_no != expected_tracking:
                raise HTTPException(
                    409, "booked YunExpress items lack immutable booking evidence")
            receipt_saga = await db.scalar(select(ErpFulfillmentSaga).where(
                ErpFulfillmentSaga.tenant_id == tid,
                ErpFulfillmentSaga.id == booked_receipt.saga_id,
                ErpFulfillmentSaga.batch_id == batch_id,
                ErpFulfillmentSaga.order_id == order_id,
            ).with_for_update())
            if (receipt_saga is None
                    or receipt_saga.tracking_no != expected_tracking):
                raise HTTPException(
                    409, "YunExpress booking evidence conflicts with fulfillment saga")
            if tracking_no and tracking_no != expected_tracking:
                raise HTTPException(
                    409, "booked YunExpress tracking number cannot be replaced")
            tracking_no = expected_tracking
        elif booked_items and carrier == "yunexpress":
            # A current YunExpress mapping without receipt evidence is also a
            # safety stop.  This catches legacy/manual edits rather than
            # allowing a caller-supplied tracking number to become an
            # apparently provider-confirmed shipment.
            raise HTTPException(
                409, "booked YunExpress items lack immutable booking evidence")
        saga_items = []
        for line in requested:
            snap = next((x for x in detail.get("items", [])
                         if x.get("id") == line.order_item_id), None)
            if not snap:
                raise HTTPException(404, "order item not found")
            remaining = (int(snap.get("qty", 0))
                         - int(snap.get("shipped_qty", 0))
                         - int(snap.get("cancelled_qty", 0)))
            if line.qty > max(0, remaining):
                raise HTTPException(
                    409, f"shipment quantity exceeds remaining quantity for "
                    f"{line.order_item_id}")
            saga_items.append({
                "order_item_id": line.order_item_id,
                "product_id": str(snap.get("product_id") or ""),
                "variant_id": str(snap.get("variant_id") or ""),
                "qty": line.qty,
            })
        # Never synthesize a tracking number from internal IDs. That value was
        # previously sent to 17TRACK as if it were a carrier-issued number,
        # creating permanent bogus registrations. All storefront fulfillment
        # now requires the real carrier tracking number; manual carriers can
        # still use their own free-form number.
        if not tracking_no:
            raise HTTPException(422, "tracking_no is required")
        rule_warehouses = {str(item.warehouse_id or "") for item in fitems
                           if item.warehouse_id}
        if len(rule_warehouses) > 1:
            raise HTTPException(409, "batch has conflicting warehouse assignments")
        required_warehouse_id = next(iter(rule_warehouses), "")
        address = detail.get("address") or {}
        destination_region = str(
            address.get("country") or address.get("country_code")
            or address.get("countryCode") or "").strip().upper()
        # Preserve the greenfield onboarding contract: a merchant with Catalog
        # stock but no ERP warehouse yet gets one neutral default warehouse.
        # Once warehouses exist, the package router below selects by region,
        # priority and actual available stock instead of always using default.
        await _default_warehouse(db, tid)
        wid = await route_fulfillment_package(
            db, tenant_id=tid, items=saga_items,
            destination_region=destination_region,
            required_warehouse_id=required_warehouse_id,
            idempotency_key=f"fulfillment-route:{batch_id}:{order_id}")
        if not wid:
            if required_warehouse_id:
                raise HTTPException(
                    409, "rule-selected warehouse is inactive or lacks stock")
            raise HTTPException(
                409, "no active warehouse can fulfill the complete package")
        for item in fitems:
            item.warehouse_id = wid
        operation_key = f"fulfillment:{batch_id}:{order_id}"
        try:
            await enqueue_fulfillment_saga(
                db, tenant_id=tid, batch_id=batch_id, order_id=order_id,
                operation_key=operation_key, warehouse_id=wid,
                carrier=carrier, tracking_no=tracking_no, items=saga_items)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        for item in fitems:
            item.status = "shipping"
            item.tracking_no = tracking_no
            item.shipped_at = None

    batch.status = "processing"
    batch.updated_at = now
    record_audit(db, auth, action="fulfillment_batch.shipment_queued",
                 entity_type="fulfillment_batch", entity_id=batch_id,
                 after={"status": batch.status, "skipped": skipped})
    await db.commit()
    # Advance immediately when possible.  The durable row remains the source
    # of truth if either this call or the downstream RPC is unavailable.
    await dispatch_pending_fulfillment_sagas(db=db)
    await db.refresh(batch)
    # Saga retry paths may roll back this request session, expiring all ORM
    # instances regardless of expire_on_commit.  Count from the owner DB rather
    # than triggering an implicit async lazy-load from expired ``items``.
    shipped = int(await db.scalar(select(func.count()).select_from(
        ErpFulfillmentItem).where(
            ErpFulfillmentItem.tenant_id == tid,
            ErpFulfillmentItem.batch_id == batch_id,
            ErpFulfillmentItem.status == "shipped")) or 0)
    return {"ok": True, "status": batch.status,
            "shipped": shipped, "queued": len(by_order) - len(skipped),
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
        "fulfillment_sagas_failed": await db.scalar(
            select(func.count()).select_from(ErpFulfillmentSaga).where(
                ErpFulfillmentSaga.tenant_id == tid,
                ErpFulfillmentSaga.status == "failed")),
        "fulfillment_sagas_dead": await db.scalar(
            select(func.count()).select_from(ErpFulfillmentSaga).where(
                ErpFulfillmentSaga.tenant_id == tid,
                ErpFulfillmentSaga.status.in_(["dead", "rejected"]))),
        "fulfillment_sagas_pending": await db.scalar(
            select(func.count()).select_from(ErpFulfillmentSaga).where(
                ErpFulfillmentSaga.tenant_id == tid,
                ErpFulfillmentSaga.status.in_([
                    "pending", "processing", "stock_applied"]))),
        # Agent approvals belong to the optional MCP consumer and are not
        # queried by the commerce health/readiness surface.  Keeping this
        # field at zero preserves the dashboard DTO without opening the Agent
        # tables from the ERP database.
        "pending_approvals": 0,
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
                checks["fulfillment_sagas_failed"] or
                checks["fulfillment_sagas_dead"] or
                checks["overdue_purchase_orders"] or
                checks["follow_ups_awaiting_connector"] or
                checks["follow_ups_failed"])
    warning = (checks["outbox_pending"] or checks["fulfillment_sagas_pending"] or
               checks["pending_approvals"] or checks["shipments_unpolled"])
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
    product_stats = await catalog_client.product_stats(tenant_id=tid, db=db)
    low_stock = await catalog_client.low_stock(tenant_id=tid, limit=1, db=db)
    own_products = await catalog_client.tenant_products(tid, limit=5000, db=db)
    listing_failed = await db.scalar(select(func.count()).select_from(
        ErpListingTask).where(ErpListingTask.tenant_id == tid,
                              ErpListingTask.status == "failed"))
    collection_failed = await db.scalar(select(func.count()).select_from(
        ErpCollectionTask).where(ErpCollectionTask.tenant_id == tid,
                                 ErpCollectionTask.status == "failed"))
    order_stats = await erp_order_client.order_stats(
        tid, product_ids=[p.get("id", "") for p in own_products], db=db)
    statuses = order_stats.get("by_status", {})
    return {
        "channel": "own_store",
        "channel_state": "connected",
        "products": {"active": int(product_stats.get("products", {}).get("active", 0) or 0)},
        "inventory": {
            "available": int(product_stats.get("products", {}).get("available", 0) or 0),
            "reserved": int(product_stats.get("products", {}).get("reserved", 0) or 0),
            "low_stock": int(low_stock.get("count", len(low_stock.get("products", []))) or 0),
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
        "last_order_at": order_stats.get("last_order_at"),
    }


@router.get("/commerce/overview")
async def commerce_overview(auth: AuthContext = Depends(get_auth),
                            db=Depends(get_db_erp)):
    return await _run_endpoint_data_api(
        "commerce_overview", auth, db, _commerce_overview_legacy,
        dimensions=("tenant", "env", "day"))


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
                          auth: AuthContext = Depends(get_auth),
                          db=Depends(get_db_erp)):
    """ERP 商家操作埋点（登录后）。

    写入统一 analytics_events（source=erp）；上报失败由前端静默降级。
    """
    if body.event not in ERP_ANALYTICS_EVENTS:
        raise HTTPException(400, f"unknown event: {body.event}")
    meta = body.meta if isinstance(body.meta, dict) else {}
    if len(meta) > 20:
        raise HTTPException(400, "meta too large")
    await erp_order_client.record_analytics(
        auth.tenant_id,
        {"event": body.event, "actor": auth.user_id,
         "session_id": (body.session_id or "")[:64],
         "path": (body.path or "")[:255], "meta": meta},
        source="erp", db=db)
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
            doris_rows = await analytics_data_api.query(
                "sales_by_product", tenant_id=tid, env="prod",
                since=since, status_in=order_contract.PAID_STATUSES,
                limit=100_000)
            return [(r["product_id"], int(r["total_qty"] or 0),
                    int(r["total_gmv_cents"] or 0)) for r in doris_rows]
        except Exception:  # noqa: BLE001
            if not _analytics_pg_fallback_enabled():
                raise
            log.warning("stats_overview: Doris query failed, falling back "
                       "to PG direct query", exc_info=True)
    report = await erp_order_client.sales(tid, since=since, limit=5000, db=db)
    return [(row.get("product_id", ""), int(row.get("qty", 0) or 0),
             int(row.get("revenue_cents", 0) or 0))
            for row in report.get("sales", [])]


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
    prods = await catalog_client.tenant_products(tid, limit=5000, db=db)
    extras = {e.product_id: e for e in
              (await db.scalars(select(ErpProductExtra).where(
                  ErpProductExtra.tenant_id == tid))).all()}
    profit = 0
    top = []
    for p in prods:
        pid = p.get("id", "")
        q, gmv = sold_map.get(pid, (0, 0))
        e = extras.get(pid)
        cost = (e.purchase_price_cents if e else 0) * q
        profit += gmv - cost
        top.append({"product_id": pid, "name": p.get("name", ""), "sold": int(q),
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
            doris_rows = await analytics_data_api.query(
                "sales_trend", tenant_id=tid, env="prod", since=since,
                status_in=order_contract.PAID_STATUSES, limit=90)
            return {str(r["dt"]): (int(r["total_qty"] or 0),
                                   int(r["total_gmv_cents"] or 0))
                   for r in doris_rows}
        except Exception:  # noqa: BLE001
            if not _analytics_pg_fallback_enabled():
                raise
            log.warning("stats_trend: Doris query failed, falling back "
                       "to PG direct query", exc_info=True)
    report = await erp_order_client.sales_trend(tid, since=since, db=db)
    return {str(row.get("dt")): (int(row.get("qty", 0) or 0),
                                  int(row.get("revenue_cents", 0) or 0))
            for row in report.get("sales", [])}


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
            rows = await analytics_data_api.query(
                "sales_by_product", tenant_id=tid, env="prod", since=since,
                status_in=order_contract.PAID_STATUSES, limit=20)
            data = "\n".join(
                f"{r.get('product_id')}: qty={r.get('total_qty')}, "
                f"gmv_cents={r.get('total_gmv_cents')}" for r in rows
            ) or "(no sales)"
        except Exception:  # noqa: BLE001
            if not _analytics_pg_fallback_enabled():
                raise
            log.warning("stats/ask: Data API query failed, falling back to PG",
                        exc_info=True)
            report = await erp_order_client.sales(tid, since=since,
                                                  limit=20, db=db)
            rows = report.get("sales", [])
            data = "\n".join(
                f"{row.get('product_name', row.get('product_id', ''))}: "
                f"qty={row.get('qty', 0)}, gmv_cents={row.get('revenue_cents', 0)}"
                for row in rows) or "(no sales)"
    else:
        report = await erp_order_client.sales(tid, since=since,
                                              limit=20, db=db)
        rows = report.get("sales", [])
        data = "\n".join(
            f"{row.get('product_name', row.get('product_id', ''))}: "
            f"qty={row.get('qty', 0)}, gmv_cents={row.get('revenue_cents', 0)}"
            for row in rows) or "(no sales)"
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
            return await analytics_data_api.query(
                "analytics_overview_erp", tenant_id=tid, env="prod",
                since=since, limit=1000)
        except Exception:  # noqa: BLE001
            if not _analytics_pg_fallback_enabled():
                raise
            log.warning("analytics_overview: ERP-segment Doris query "
                       "failed, falling back to PG direct query",
                       exc_info=True)
    return await erp_order_client.analytics_overview(
        tid, source="erp", since=since, limit=1000, db=db)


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
            return await analytics_data_api.query(
                "analytics_overview_buyer", tenant_id=ptid, env="prod",
                since=since, limit=1000)
        except Exception:  # noqa: BLE001
            if not _analytics_pg_fallback_enabled():
                raise
            log.warning("analytics_overview: buyer-segment Doris query "
                       "failed, falling back to PG direct query",
                       exc_info=True)
    buyer = await erp_order_client.analytics_overview(
        ptid, source="shopfront", since=since, limit=1000,
        platform_scope=True, db=db)
    # Order returns a generic event aggregation DTO.  The Data API contract
    # exposes the checkout funnel as a named field, so normalize the RPC
    # response at this boundary instead of making the shared response shaper
    # depend on which backend happened to serve the request.
    buyer = dict(buyer or {})
    funnel_names = {"product_view", "add_to_cart", "begin_checkout",
                    "payment_success", "payment_fail"}
    buyer.setdefault(
        "funnel",
        [row for row in buyer.get("events", [])
         if row.get("event") in funnel_names],
    )
    return buyer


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


@router.get("/analytics/merchant-funnel")
async def merchant_funnel(days: int = Query(7, ge=1, le=90),
                          market: str = Query("", max_length=2),
                          since: str = Query("", max_length=64),
                          until: str = Query("", max_length=64),
                          auth: AuthContext = Depends(get_auth),
                          db=Depends(get_db_erp)):
    """Merchant-scoped storefront funnel backed by Order-owned facts only."""
    return await erp_order_client.merchant_funnel(
        auth.tenant_id, days=days, market=market, since=since, until=until,
        db=db)


# ============================================================
# 商城运营补充能力：订单、售后、优惠券（已有 ERP 商品/采购不重复实现）
# ============================================================
async def _shop_order_for_tenant(db, tid: str, order_id: str):
    try:
        order = await erp_order_client.order_detail(order_id, tid, db=db)
    except HTTPException as exc:
        if exc.status_code == 404:
            return None
        raise
    return None if order.get("is_test") else order


async def _shop_order_public(order: dict, buyer=None) -> dict:
    items = order.get("items", [])
    shipments = order.get("shipments", [])
    buyer_email = (getattr(buyer, "email", "") if buyer else "")
    return {
        "id": order.get("id", ""),
        "order_no": order.get("order_no", ""),
        "status": order.get("status", ""),
        "is_guest": not order.get("user_id"),
        "buyer_email": buyer_email or order.get("guest_email", ""),
        "subtotal_cents": order.get("subtotal_cents", 0),
        "shipping_fee_cents": order.get("shipping_fee_cents", 0),
        "discount_cents": order.get("discount_cents", 0),
        "coupon_code": order.get("coupon_code", ""),
        "tax_cents": order.get("tax_cents", 0),
        "duty_cents": order.get("duty_cents", 0),
        "total_cents": order.get("total_cents", 0),
        "currency": order.get("currency", "USD"),
        "address": order.get("address", {}),
        "subscription": order.get("subscription"),
        "items": [{
            "id": item.get("id", ""),
            "product_id": item.get("product_id", ""),
            "product_name": item.get("product_name", ""),
            "variant_id": item.get("variant_id", ""),
            "variant_sku": item.get("variant_sku", ""),
            "variant_label": item.get("variant_label", ""),
            "unit_price_cents": item.get("unit_price_cents", 0),
            "qty": item.get("qty", 0),
            "sale_snapshot": item.get("sale_snapshot") or {},
            "customization": item.get("customization") or {},
        } for item in items],
        "shipments": [{
            "id": shipment.get("id", ""),
            "carrier": shipment.get("carrier", ""),
            "tracking_no": shipment.get("tracking_no", ""),
            "status": shipment.get("status", ""),
        } for shipment in shipments],
        "shipment": shipments[-1] if shipments else None,
        "paid_at": order.get("paid_at"),
        "created_at": order.get("created_at"),
    }


# ``tenant_orders_page`` is an Order-owner RPC: its ``total`` is calculated
# before its SQL ``OFFSET/LIMIT`` and therefore remains the only source of
# truth for the workbench page metadata.  Do not replace this with a larger
# local prefix followed by Python slicing; that was the former 200-row data
# loss bug in this view.
_SHOP_ORDER_PAGE_MAX = 10_000
_SHOP_ORDER_PAGE_SIZE_MAX = 100
_SHOP_ORDER_EXPORT_MAX_ROWS = 500
_SHOP_ORDER_SEARCH_MAX_SCAN = 1_000
_SHOP_ORDER_SCAN_PAGE_SIZE = 100


def _shop_order_page_envelope(data, *, offset: int, limit: int) -> tuple[list[dict], int, bool]:
    """Validate one exact, Order-owned page before ERP serializes it.

    A missing total or an echoed offset/limit mismatch is not a harmless
    compatibility issue: returning an apparent final page would hide orders.
    Fail closed instead so the operator can retry after the owner service is
    healthy again.
    """
    if not isinstance(data, dict):
        raise HTTPException(503, "Order pagination response is invalid")
    rows = data.get("orders")
    total = data.get("total")
    declared_offset = data.get("offset")
    declared_limit = data.get("limit")
    if (not isinstance(rows, list)
            or not isinstance(total, int) or isinstance(total, bool)
            or total < 0
            or declared_offset != offset or declared_limit != limit
            or len(rows) > limit
            or any(not isinstance(row, dict) or not str(row.get("id") or "")
                   for row in rows)):
        raise HTTPException(503, "Order pagination response is incomplete")
    has_more = data.get("has_more")
    if not isinstance(has_more, bool):
        raise HTTPException(503, "Order pagination response is incomplete")
    return rows, total, has_more


async def _shop_order_source_page(db, tenant_id: str, *, status: str,
                                  limit: int, offset: int) -> tuple[list[dict], int, bool]:
    data = await erp_order_client.tenant_orders_page(
        tenant_id, status=status, limit=limit, offset=offset, db=db)
    return _shop_order_page_envelope(data, offset=offset, limit=limit)


async def _collect_shop_order_source_rows(db, tenant_id: str, *, status: str,
                                          max_rows: int) -> list[dict]:
    """Read a complete bounded Order set, detecting a moving source set.

    CSV must never return the first N rows when the owner reports more.  A
    direct in-process transaction is not available across the ERP/Order
    boundary, so compare the owner ``total``, offsets and identities on every
    page and make the caller retry if the set moves during collection.
    """
    offset = 0
    expected_total: int | None = None
    rows: list[dict] = []
    seen_ids: set[str] = set()
    while True:
        batch, total, has_more = await _shop_order_source_page(
            db, tenant_id, status=status, limit=_SHOP_ORDER_SCAN_PAGE_SIZE,
            offset=offset)
        if expected_total is None:
            expected_total = total
            if expected_total > max_rows:
                raise HTTPException(
                    422,
                    f"orders export/search exceeds the synchronous {max_rows}-row limit; refine filters or use explicit export pages",
                )
        elif total != expected_total:
            raise HTTPException(409, "orders changed while collecting; retry")

        expected_has_more = offset + len(batch) < expected_total
        if has_more != expected_has_more:
            raise HTTPException(409, "orders changed while collecting; retry")
        if expected_has_more and not batch:
            raise HTTPException(409, "orders changed while collecting; retry")
        for row in batch:
            order_id = str(row["id"])
            if order_id in seen_ids:
                raise HTTPException(409, "orders changed while collecting; retry")
            seen_ids.add(order_id)
        rows.extend(batch)
        if not expected_has_more:
            break
        offset += len(batch)

    if expected_total is None or len(rows) != expected_total:
        raise HTTPException(409, "orders changed while collecting; retry")
    return rows


async def _shop_order_buyer(db, user_id: str, cache: dict[str, dict]) -> dict:
    """Resolve one buyer once through the Platform authority."""
    if not user_id:
        return {}
    if user_id not in cache:
        buyer = await platform_client.user_brief(user_id, db=db)
        if not isinstance(buyer, dict):
            raise HTTPException(503, "Platform buyer response is invalid")
        cache[user_id] = buyer
    return cache[user_id]


async def _shop_order_public_rows(db, tenant_id: str, source_rows: list[dict], *,
                                  buyer_cache: dict[str, dict] | None = None,
                                  require_unchanged: bool = False) -> list[dict]:
    """Hydrate only the current page through the Order detail RPC.

    List pages deliberately do not query the Order database from ERP.  Export
    and exhaustive keyword search additionally compare ``updated_at`` to the
    source page, so a CSV is either complete or rejected instead of mixing
    pre- and post-update order facts.
    """
    buyers = buyer_cache if buyer_cache is not None else {}
    output: list[dict] = []
    for source in source_rows:
        order_id = str(source["id"])
        detail = await erp_order_client.order_detail(order_id, tenant_id, db=db)
        if not isinstance(detail, dict) or str(detail.get("id") or "") != order_id:
            raise HTTPException(503, "Order detail response is invalid")
        if require_unchanged:
            source_updated = source.get("updated_at")
            detail_updated = detail.get("updated_at")
            if not source_updated or not detail_updated or source_updated != detail_updated:
                raise HTTPException(409, "orders changed while collecting; retry")
        buyer = await _shop_order_buyer(db, str(detail.get("user_id") or ""), buyers)
        output.append(await _shop_order_public(detail, ns(buyer)))
    return output


async def _shop_order_keyword_source_rows(db, tenant_id: str, *, status: str,
                                          keyword: str) -> tuple[list[dict], dict[str, dict]]:
    """Return an exact, bounded keyword result set before local pagination.

    Registered buyer emails belong to Platform rather than Order, so this
    cannot be expressed as an Order SQL predicate.  We scan the complete
    owner-owned set only up to a conservative bound and reject broader scans
    rather than claim a partial email-search result.
    """
    source_rows = await _collect_shop_order_source_rows(
        db, tenant_id, status=status, max_rows=_SHOP_ORDER_SEARCH_MAX_SCAN)
    needle = keyword.casefold()
    buyer_cache: dict[str, dict] = {}
    matched: list[dict] = []
    for source in source_rows:
        buyer = await _shop_order_buyer(
            db, str(source.get("user_id") or ""), buyer_cache)
        haystack = " ".join((
            str(source.get("order_no") or ""),
            str(source.get("guest_email") or ""),
            str(buyer.get("email") or ""),
        )).casefold()
        if needle in haystack:
            matched.append(source)
    return matched, buyer_cache


def _shop_order_page_meta(*, page: int, page_size: int, total: int,
                          row_count: int) -> dict:
    offset = (page - 1) * page_size
    return {
        "page": page,
        "page_size": page_size,
        "total": total,
        "has_more": offset + row_count < total,
    }


def _shop_order_csv_safe(value) -> str:
    """Keep supplier/buyer/product text from becoming an Excel formula."""
    text = "" if value is None else str(value)
    return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text


def _shop_orders_csv(rows: list[dict]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["订单号", "状态", "币种", "小计(元)", "运费(元)",
                     "折扣(元)", "总额(元)", "下单时间", "支付时间",
                     "商品清单", "买家邮箱", "收件人", "电话", "国家",
                     "详细地址"])
    for order in rows:
        address = order.get("address") or {}
        address = address if isinstance(address, dict) else {}
        items = order.get("items") or []
        items = items if isinstance(items, list) else []
        product_list = " | ".join(
            f"{item.get('product_name', '')} x{item.get('qty', 0)}"
            for item in items if isinstance(item, dict))
        writer.writerow([
            _shop_order_csv_safe(order.get("order_no", "")),
            _shop_order_csv_safe(order.get("status", "")),
            _shop_order_csv_safe(order.get("currency", "USD")),
            f"{int(order.get('subtotal_cents', 0) or 0) / 100:.2f}",
            f"{int(order.get('shipping_fee_cents', 0) or 0) / 100:.2f}",
            f"{int(order.get('discount_cents', 0) or 0) / 100:.2f}",
            f"{int(order.get('total_cents', 0) or 0) / 100:.2f}",
            _shop_order_csv_safe(order.get("created_at", "")),
            _shop_order_csv_safe(order.get("paid_at") or ""),
            _shop_order_csv_safe(product_list),
            _shop_order_csv_safe(order.get("buyer_email", "")),
            _shop_order_csv_safe(address.get("name", "")),
            _shop_order_csv_safe(address.get("phone", "")),
            _shop_order_csv_safe(address.get("country", "")),
            _shop_order_csv_safe(", ".join(
                str(value) for value in [address.get("line1"), address.get("line2"),
                                          address.get("city"), address.get("state"),
                                          address.get("zip")] if value)),
        ])
    return "\ufeff" + buf.getvalue()


@router.get("/shop/orders")
async def list_shop_orders(
        status: str = Query("", max_length=32),
        q: str = Query("", max_length=128),
        page: int = Query(1, ge=1, le=_SHOP_ORDER_PAGE_MAX),
        page_size: int = Query(50, ge=1, le=_SHOP_ORDER_PAGE_SIZE_MAX),
        auth: AuthContext = Depends(get_auth)):
    """Return one stable, tenant-owned workbench order page.

    ``q`` supports order number plus guest/registered buyer email.  Because
    the latter crosses the Platform identity boundary, it is exhaustive only
    within the explicit 1,000-row synchronous scan limit; broader searches
    fail rather than pretending the current page is complete.
    """
    keyword = q.strip()
    offset = (page - 1) * page_size
    async with session_for(ERP) as db:
        if keyword:
            source_rows, buyer_cache = await _shop_order_keyword_source_rows(
                db, auth.tenant_id, status=status, keyword=keyword)
            total = len(source_rows)
            page_rows = source_rows[offset:offset + page_size]
            result = await _shop_order_public_rows(
                db, auth.tenant_id, page_rows, buyer_cache=buyer_cache,
                require_unchanged=True)
        else:
            page_rows, total, _ = await _shop_order_source_page(
                db, auth.tenant_id, status=status, limit=page_size,
                offset=offset)
            result = await _shop_order_public_rows(
                db, auth.tenant_id, page_rows)
        pagination = _shop_order_page_meta(
            page=page, page_size=page_size, total=total,
            row_count=len(result))
        return {"orders": result, "pagination": pagination, **pagination,
                "limit": page_size, "offset": offset}


@router.get("/shop/orders/export.csv")
async def export_shop_orders(
        status: str = Query("", max_length=32),
        q: str = Query("", max_length=128),
        page: int = Query(0, ge=0, le=_SHOP_ORDER_PAGE_MAX),
        page_size: int = Query(_SHOP_ORDER_EXPORT_MAX_ROWS, ge=1,
                               le=_SHOP_ORDER_EXPORT_MAX_ROWS),
        auth: AuthContext = Depends(get_auth)):
    """Export a complete safe-size CSV, or one explicitly labeled CSV page.

    ``page=0`` (the compatibility default) means a complete export and is
    rejected before any CSV bytes are returned when it would exceed 500 rows.
    ``page>=1`` intentionally exports only that numbered page and advertises
    the total/continuation in response headers; callers can page through all
    records without any hidden truncation.
    """
    keyword = q.strip()
    offset = (page - 1) * page_size if page else 0
    if page and offset > 1_000_000:
        raise HTTPException(422, "export page offset is too large")
    async with session_for(ERP) as db:
        if keyword:
            source_rows, buyer_cache = await _shop_order_keyword_source_rows(
                db, auth.tenant_id, status=status, keyword=keyword)
            total = len(source_rows)
            if page == 0:
                if total > _SHOP_ORDER_EXPORT_MAX_ROWS:
                    raise HTTPException(
                        422,
                        f"orders export exceeds the synchronous {_SHOP_ORDER_EXPORT_MAX_ROWS}-row limit; refine filters or use explicit page/page_size export",
                    )
                selected = source_rows
            else:
                selected = source_rows[offset:offset + page_size]
            rows = await _shop_order_public_rows(
                db, auth.tenant_id, selected, buyer_cache=buyer_cache,
                require_unchanged=True)
        elif page == 0:
            source_rows = await _collect_shop_order_source_rows(
                db, auth.tenant_id, status=status,
                max_rows=_SHOP_ORDER_EXPORT_MAX_ROWS)
            total = len(source_rows)
            rows = await _shop_order_public_rows(
                db, auth.tenant_id, source_rows, require_unchanged=True)
        else:
            selected, total, _ = await _shop_order_source_page(
                db, auth.tenant_id, status=status, limit=page_size,
                offset=offset)
            rows = await _shop_order_public_rows(
                db, auth.tenant_id, selected, require_unchanged=True)

    has_more = page > 0 and offset + len(rows) < total
    filename = (f"orders_export_page_{page}.csv" if page
                else "orders_export.csv")
    return Response(
        content=_shop_orders_csv(rows), media_type="text/csv",
        headers={
            "Content-Disposition": f"attachment; filename={filename}",
            "X-Export-Complete": "true" if page == 0 else "false",
            "X-Export-Page": str(page),
            "X-Export-Page-Size": str(len(rows) if page == 0 else page_size),
            "X-Export-Total": str(total),
            "X-Export-Has-More": "true" if has_more else "false",
        })


@router.get("/shop/orders/{order_id}")
async def shop_order_detail(order_id: str,
                            auth: AuthContext = Depends(get_auth)):
    async with session_for(ERP) as db:
        order = await _shop_order_for_tenant(db, auth.tenant_id, order_id)
        if not order:
            raise HTTPException(404, "order not found")
        buyer = ns(await platform_client.user_brief(
            order.get("user_id", ""), db=db))
        return {"order": await _shop_order_public(order, buyer)}


@router.get("/shop/shipments/{shipment_id}/tracking")
async def shop_shipment_tracking(shipment_id: str,
                                 auth: AuthContext = Depends(get_auth)):
    async with session_for(ERP) as db:
        data = await erp_order_client.shipment_tracking(
            shipment_id, auth.tenant_id, db=db)
        shipment = data.get("shipment", {})
        return {"carrier": shipment.get("carrier", ""),
                "tracking_no": shipment.get("tracking_no", ""),
                "status": shipment.get("status", ""),
                "track17_registered": bool(shipment.get("track17_registered")),
                "shipped_at": shipment.get("shipped_at"),
                "delivered_at": shipment.get("delivered_at"),
                "events": data.get("events", [])}


class ShopOrderRefundIn(BaseModel):
    amount_cents: int | None = Field(None, ge=1)


class ShopAfterSalesDecisionIn(BaseModel):
    # Identity is issued by the authenticated ERP request and signed by the
    # Order client. Browser JSON cannot supply or override actor/tenant data.
    model_config = ConfigDict(extra="forbid")
    decision_reason: str = Field(..., min_length=1, max_length=1000)

    @field_validator("decision_reason")
    @classmethod
    def validate_decision_reason(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("decision_reason must not be blank")
        return value


class ShopReturnDecisionIn(ShopAfterSalesDecisionIn):
    return_address: dict = Field(default_factory=dict)
    note: str = Field(default="", max_length=2000)


def _shop_decision_operation_key(kind: str, request_id: str, action: str) -> str:
    return f"erp:{kind}:{request_id}:{action}"


async def _erp_audit_for_operation(db, *, tenant_id: str, action: str,
                                   entity_id: str, operation_key: str):
    rows = (await db.scalars(select(ErpAuditEvent).where(
        ErpAuditEvent.tenant_id == tenant_id,
        ErpAuditEvent.action == action,
        ErpAuditEvent.entity_id == entity_id).limit(50))).all()
    return next((row for row in rows
                 if (row.metadata_json or {}).get("operation_key") == operation_key),
                None)


async def _commit_shop_after_sales_audit(
        db, auth: AuthContext, *, action: str, entity_id: str,
        before: dict, after: dict, metadata: dict) -> None:
    """Commit only the narrow ERP audit fact, with a retryable failure edge."""
    try:
        record_audit(db, auth, action=action, entity_type="refund_request"
                     if "refund" in action else "return_request",
                     entity_id=entity_id, before=before, after=after,
                     metadata=metadata)
        await db.commit()
    except Exception as exc:  # noqa: BLE001
        await db.rollback()
        raise HTTPException(503, "ERP audit persistence failed") from exc


@router.post("/shop/orders/{order_id}/refund")
async def refund_shop_order(order_id: str, req: ShopOrderRefundIn | None = None,
                            auth: AuthContext = Depends(_erp_operator)):
    async with session_for(ERP) as db:
        order = await _shop_order_for_tenant(db, auth.tenant_id, order_id)
        if not order:
            raise HTTPException(404, "order not found")
        return await erp_order_client.refund_order(
            order_id, auth.tenant_id,
            (req.amount_cents or 0) if req else 0,
            actor_id=auth.user_id, db=db)


def _shop_refund_public(rr: dict, order: dict, buyer) -> dict:
    amount = rr.get("amount_cents", 0) or order.get("total_cents", 0)
    return {"id": rr.get("id", ""), "order_id": rr.get("order_id", ""),
            "order_no": order.get("order_no", ""),
            "total_cents": order.get("total_cents", 0),
            "amount_cents": amount, "currency": order.get("currency", "USD"),
            "order_status": order.get("status", ""),
            "buyer_email": (getattr(buyer, "email", "") if buyer else "")
                           or order.get("guest_email", ""),
            "reason": rr.get("reason", ""), "status": rr.get("status", ""),
            "partial": bool(rr.get("amount_cents", 0)
                             and rr["amount_cents"] < order.get("total_cents", 0)),
            "refund_id": rr.get("refund_id", ""),
            "reviewed_by": rr.get("reviewed_by", ""),
            "reviewed_at": rr.get("reviewed_at"),
            "updated_at": rr.get("updated_at"),
            "audit": rr.get("audit", {
                "decision": rr.get("status", "") if rr.get("reviewed_at") else "",
                "actor_id": rr.get("reviewed_by", ""),
                "decided_at": rr.get("reviewed_at"),
            }),
            "created_at": rr.get("created_at")}


async def _shop_refund_for_tenant(db, tid: str, request_id: str):
    try:
        return await erp_order_client.refund_detail(request_id, tid, db=db)
    except HTTPException as exc:
        if exc.status_code == 404:
            return None
        raise


@router.get("/shop/refund-requests")
async def list_shop_refund_requests(status: str = "",
                                    auth: AuthContext = Depends(get_auth)):
    async with session_for(ERP) as db:
        result = await erp_order_client.refund_requests(
            auth.tenant_id, status=status, limit=200, db=db)
        rows = result.get("refund_requests", [])
        output = []
        for row in rows:
            order = await erp_order_client.order_detail(
                row["order_id"], auth.tenant_id, db=db)
            buyer = ns(await platform_client.user_brief(
                order.get("user_id", ""), db=db))
            output.append(_shop_refund_public(row, order, buyer))
        return {"refund_requests": output}


@router.post("/shop/refund-requests/{request_id}/approve")
async def approve_shop_refund(request_id: str,
                              body: ShopAfterSalesDecisionIn,
                              auth: AuthContext = Depends(_erp_admin)):
    async with session_for(ERP) as db:
        rr = await _shop_refund_for_tenant(db, auth.tenant_id, request_id)
        if not rr:
            raise HTTPException(404, "refund request not found")
        # Order owns the payment provider and validates terminal refund
        # success before it marks the request approved.  ERP must never turn
        # an operator click into a local-only "approved" status.
        operation_key = _shop_decision_operation_key(
            "refund", request_id, "approved")
        result = await erp_order_client.approve_refund(
            request_id, auth.tenant_id, actor_id=auth.user_id,
            decision_reason=body.decision_reason,
            operation_key=operation_key, db=db)
        audit_action = "shop_refund.approved"
        existing_audit = await _erp_audit_for_operation(
            db, tenant_id=auth.tenant_id, action=audit_action,
            entity_id=request_id, operation_key=operation_key)
        if existing_audit and (
                (existing_audit.after_json or {}).get("decision_reason") !=
                body.decision_reason):
            raise HTTPException(409, "operation key has a different decision reason")
        if not existing_audit:
            await _commit_shop_after_sales_audit(
                db, auth, action=audit_action, entity_id=request_id,
                before={"status": rr.get("status"),
                        "reason": rr.get("reason", "")},
                after={"status": result.get("status"),
                       "refund_id": result.get("refund_id", ""),
                       "reviewed_by": auth.user_id,
                       "reviewed_at": result.get("reviewed_at", ""),
                       "decision_reason": body.decision_reason},
                metadata={"order_id": rr.get("order_id", ""),
                          "request_reason": rr.get("reason", ""),
                          "decision_reason": body.decision_reason,
                          "operation_key": operation_key})
        return result


@router.post("/shop/refund-requests/{request_id}/reject")
async def reject_shop_refund(request_id: str,
                             body: ShopAfterSalesDecisionIn,
                             auth: AuthContext = Depends(_erp_admin)):
    async with session_for(ERP) as db:
        rr = await _shop_refund_for_tenant(db, auth.tenant_id, request_id)
        if not rr:
            raise HTTPException(404, "refund request not found")
        operation_key = _shop_decision_operation_key(
            "refund", request_id, "rejected")
        result = await erp_order_client.decide_refund(
            request_id, auth.tenant_id, "rejected", actor_id=auth.user_id,
            decision_reason=body.decision_reason,
            operation_key=operation_key, db=db)
        audit_action = "shop_refund.rejected"
        existing_audit = await _erp_audit_for_operation(
            db, tenant_id=auth.tenant_id, action=audit_action,
            entity_id=request_id, operation_key=operation_key)
        if existing_audit and (
                (existing_audit.after_json or {}).get("decision_reason") !=
                body.decision_reason):
            raise HTTPException(409, "operation key has a different decision reason")
        if not existing_audit:
            await _commit_shop_after_sales_audit(
                db, auth, action=audit_action, entity_id=request_id,
                before={"status": rr.get("status"),
                        "reason": rr.get("reason", "")},
                after={"status": result.get("status"),
                       "reviewed_by": auth.user_id,
                       "reviewed_at": result.get("reviewed_at", ""),
                       "decision_reason": body.decision_reason},
                metadata={"order_id": rr.get("order_id", ""),
                          "request_reason": rr.get("reason", ""),
                          "decision_reason": body.decision_reason,
                          "operation_key": operation_key})
        return result


def _shop_return_public(row: dict, order: dict, buyer) -> dict:
    return {
        **row,
        "order_no": order.get("order_no", row.get("order_no", "")),
        "buyer_email": (getattr(buyer, "email", "") if buyer else "")
                       or order.get("guest_email", ""),
        "order_status": order.get("status", ""),
        "currency": order.get("currency", "USD"),
    }


async def _shop_return_for_tenant(db, tid: str, request_id: str):
    try:
        return await erp_order_client.return_detail(request_id, tid, db=db)
    except HTTPException as exc:
        if exc.status_code == 404:
            return None
        raise


@router.get("/shop/return-requests")
async def list_shop_return_requests(
        status: str = "", page: int = Query(1, ge=1),
        page_size: int = Query(50, ge=1, le=200),
        auth: AuthContext = Depends(get_auth)):
    async with session_for(ERP) as db:
        result = await erp_order_client.return_requests(
            auth.tenant_id, status=status, page=page, page_size=page_size, db=db)
        output = []
        for row in result.get("returns", []):
            order = await erp_order_client.order_detail(
                row["order_id"], auth.tenant_id, db=db)
            buyer = ns(await platform_client.user_brief(
                order.get("user_id", ""), db=db))
            output.append(_shop_return_public(row, order, buyer))
        return {**result, "returns": output}


@router.post("/shop/return-requests/{request_id}/approve")
async def approve_shop_return(
        request_id: str, body: ShopReturnDecisionIn,
        auth: AuthContext = Depends(_erp_admin)):
    async with session_for(ERP) as db:
        before = await _shop_return_for_tenant(db, auth.tenant_id, request_id)
        if not before:
            raise HTTPException(404, "return request not found")
        operation_key = _shop_decision_operation_key(
            "return", request_id, "approved")
        result = await erp_order_client.decide_return(
            request_id, auth.tenant_id, "approve", actor_id=auth.user_id,
            return_address=body.return_address or before.get("return_address") or {},
            note=body.note, decision_reason=body.decision_reason,
            operation_key=operation_key, db=db)
        audit_action = "shop_return.approved"
        existing_audit = await _erp_audit_for_operation(
            db, tenant_id=auth.tenant_id, action=audit_action,
            entity_id=request_id, operation_key=operation_key)
        if existing_audit and (
                (existing_audit.after_json or {}).get("decision_reason") !=
                body.decision_reason):
            raise HTTPException(409, "operation key has a different decision reason")
        if not existing_audit:
            try:
                record_audit(db, auth, action=audit_action,
                             entity_type="return_request", entity_id=request_id,
                             before={"status": before.get("status")},
                             after={"status": result.get("status"),
                                    "reason": result.get("reason", ""),
                                    "note": result.get("note", ""),
                                    "decision_reason": body.decision_reason,
                                    "audit": result.get("audit")},
                             metadata={"order_id": result.get("order_id", ""),
                                       "decision_reason": body.decision_reason,
                                       "operation_key": operation_key})
                await db.commit()
            except Exception as exc:  # noqa: BLE001
                await db.rollback()
                raise HTTPException(503, "ERP audit persistence failed") from exc
        return result


@router.post("/shop/return-requests/{request_id}/reject")
async def reject_shop_return(
        request_id: str, body: ShopAfterSalesDecisionIn,
        auth: AuthContext = Depends(_erp_admin)):
    async with session_for(ERP) as db:
        before = await _shop_return_for_tenant(db, auth.tenant_id, request_id)
        if not before:
            raise HTTPException(404, "return request not found")
        operation_key = _shop_decision_operation_key(
            "return", request_id, "rejected")
        result = await erp_order_client.decide_return(
            request_id, auth.tenant_id, "reject", actor_id=auth.user_id,
            decision_reason=body.decision_reason,
            operation_key=operation_key, db=db)
        audit_action = "shop_return.rejected"
        existing_audit = await _erp_audit_for_operation(
            db, tenant_id=auth.tenant_id, action=audit_action,
            entity_id=request_id, operation_key=operation_key)
        if existing_audit and (
                (existing_audit.after_json or {}).get("decision_reason") !=
                body.decision_reason):
            raise HTTPException(409, "operation key has a different decision reason")
        if not existing_audit:
            try:
                record_audit(db, auth, action=audit_action,
                             entity_type="return_request", entity_id=request_id,
                             before={"status": before.get("status")},
                             after={"status": result.get("status"),
                                    "reason": result.get("reason", ""),
                                    "note": result.get("note", ""),
                                    "decision_reason": body.decision_reason,
                                    "audit": result.get("audit")},
                             metadata={"order_id": result.get("order_id", ""),
                                       "decision_reason": body.decision_reason,
                                       "operation_key": operation_key})
                await db.commit()
            except Exception as exc:  # noqa: BLE001
                await db.rollback()
                raise HTTPException(503, "ERP audit persistence failed") from exc
        return result


class ShopCouponIn(BaseModel):
    code: str
    kind: str = "percent"
    value: int = 0
    min_subtotal_cents: int = 0
    max_uses: int = 0
    expires_at: str | None = None
    active: bool = True


def _shop_coupon_public(coupon: dict) -> dict:
    return {"id": coupon.get("id", ""), "code": coupon.get("code", ""),
            "kind": coupon.get("kind", "percent"), "value": coupon.get("value", 0),
            "min_subtotal_cents": coupon.get("min_subtotal_cents", 0),
            "max_uses": coupon.get("max_uses", 0),
            "used_count": coupon.get("used_count", 0),
            "expires_at": coupon.get("expires_at"),
            "active": bool(coupon.get("active", False))}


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
    data = await erp_order_client.coupons(auth.tenant_id, limit=200, db=db)
    return {"coupons": [_shop_coupon_public(row)
                         for row in data.get("coupons", [])]}


@router.post("/shop/coupons")
async def create_shop_coupon(req: ShopCouponIn,
                             auth: AuthContext = Depends(_erp_admin),
                             db=Depends(get_db_erp)):
    code = _validate_shop_coupon(req)
    coupon = await erp_order_client.create_coupon(
        auth.tenant_id, {"code": code, "kind": req.kind, "value": req.value,
                         "min_subtotal_cents": req.min_subtotal_cents,
                         "max_uses": req.max_uses, "active": req.active,
                         "expires_at": req.expires_at or ""}, db=db)
    return _shop_coupon_public(coupon)


@router.put("/shop/coupons/{coupon_id}")
async def update_shop_coupon(coupon_id: str, req: ShopCouponIn,
                             auth: AuthContext = Depends(_erp_admin),
                             db=Depends(get_db_erp)):
    code = _validate_shop_coupon(req)
    coupon = await erp_order_client.update_coupon(
        coupon_id, auth.tenant_id,
        {"code": code, "kind": req.kind, "value": req.value,
         "min_subtotal_cents": req.min_subtotal_cents,
         "max_uses": req.max_uses, "active": req.active,
         "expires_at": req.expires_at or ""}, db=db)
    return _shop_coupon_public(coupon)


@router.delete("/shop/coupons/{coupon_id}")
async def delete_shop_coupon(coupon_id: str,
                             auth: AuthContext = Depends(_erp_admin),
                             db=Depends(get_db_erp)):
    return await erp_order_client.delete_coupon(coupon_id, auth.tenant_id, db=db)


@router.get("/shop/coupons/{coupon_id}/usages")
async def shop_coupon_usages(coupon_id: str,
                             auth: AuthContext = Depends(get_auth),
                             db=Depends(get_db_erp)):
    data = await erp_order_client.coupon_usages(coupon_id, auth.tenant_id,
                                                limit=200, db=db)
    coupon = data.get("coupon", {})
    output = []
    for row in data.get("orders", []):
        detail = await erp_order_client.order_detail(row["id"], auth.tenant_id, db=db)
        buyer = ns(await platform_client.user_brief(detail.get("user_id", ""), db=db))
        output.append({"order_no": row.get("order_no", ""),
                       "status": row.get("status", ""),
                       "discount_cents": row.get("discount_cents", 0),
                       "total_cents": detail.get("total_cents", 0),
                       "currency": detail.get("currency", "USD"),
                       "buyer_email": (getattr(buyer, "email", "") if buyer else "")
                       or detail.get("guest_email", ""),
                       "created_at": row.get("created_at")})
    return {"code": coupon.get("code", ""), "usages": output}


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
    product_stats = await catalog_client.product_stats(tenant_id=ptid, db=db)
    n_products = product_stats.get("products", {}).get("active", 0)
    n_cats = len(await catalog_client.categories(ptid, db=db))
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
    - 平台自营租户 → 使用平台默认店铺，不进入商家入驻流程
    """
    tid = auth.tenant_id
    is_platform_shop = auth.account_type == "self_operated"
    # Identity approves self-store identities; Catalog alone provisions their
    # storefront authority, idempotently, without cross-database writes.
    shop = (await platform_client.ensure_self_operated_shop(tid, db=db)
            if is_platform_shop
            else await platform_client.seller_shop_by_tenant(tid, db=db))
    product_stats = await catalog_client.product_stats(tenant_id=tid, db=db)
    n_total = product_stats.get("products", {}).get("total", 0)
    n_active = product_stats.get("products", {}).get("active", 0)
    if not shop.get("exists"):
        return {"shop": None, "is_platform_shop": False,
                "product_total": int(n_total),
                "product_active": int(n_active),
                "frontend_visible": False,
                "storefront_url": "",
                "hint": "该租户尚未开通店铺，请在平台管理端提交入驻申请"}
    active = shop.get("status") == "active"
    base = settings.PUBLIC_BASE_URL.rstrip("/")
    return {
        "shop": {"id": shop["id"], "store_name": shop["store_name"],
                 "store_slug": shop["store_slug"], "store_logo": shop["store_logo"],
                 "description": shop["description"], "status": shop["status"],
                 "commission_rate_bps": shop["commission_rate_bps"],
                 "store_names": shop.get("store_names", {})},
        "is_platform_shop": is_platform_shop,
        "product_total": int(n_total), "product_active": int(n_active),
        "frontend_visible": bool(active and n_active > 0),
        "storefront_url": f"{base}/shop/{shop['store_slug']}" if active else "",
        "hint": ("自营店营业中" if is_platform_shop and active else
                 ("营业中" if active else
                 ("审核通过，等待激活" if shop["status"] == "approved" else
                  ("入驻审核中" if shop["status"] == "apply" else
                   ("入驻被拒绝，可重新申请" if shop["status"] == "rejected"
                    else "店铺已冻结"))))),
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
    shop = await platform_client.seller_shop_by_tenant(tid, db=db)
    if shop.get("exists") and shop.get("status") in ("active", "approved"):
        raise HTTPException(409, f"shop already {shop['status']}")
    slug = body.store_slug.strip().lower() \
        or (body.store_name.strip().lower().replace(" ", "-"))
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,62}[a-z0-9]", slug):
        raise HTTPException(400, "store_slug must be 3-64 chars, "
                                 "lowercase letters/digits/hyphens")
    result = await platform_client.apply_seller_shop(
        tenant_id=tid, actor_id=auth.user_id, actor_kind=auth.actor_kind,
        store_name=body.store_name.strip(), store_slug=slug,
        store_logo=body.store_logo.strip(), description=body.description.strip(),
        contact_email=body.contact_email.strip(), names=body.store_names, db=db)
    record_audit(db, auth, action="website.shop.apply",
                 entity_type="seller_shop", entity_id=result["shop_id"],
                 after={"store_name": body.store_name.strip(),
                        "store_slug": slug})
    await db.commit()
    return result


# ============================================================
# 13. 商家结算（分账）：余额 / 台账流水 / 提现申请
# ============================================================
def _payout_public(p: dict) -> dict:
    return {"id": p.get("id", ""), "tenant_id": p.get("tenant_id", ""),
            "amount_cents": p.get("amount_cents", 0),
            "currency": p.get("currency", "USD"), "status": p.get("status", ""),
            "method": p.get("method", ""),
            "account_info": p.get("account_info", ""),
            "seller_note": p.get("seller_note", ""),
            "admin_note": p.get("admin_note", ""),
            "external_ref": p.get("external_ref", ""),
            "created_at": p.get("created_at"), "settled_at": p.get("settled_at")}


class PayoutRequestIn(BaseModel):
    amount_cents: int = Field(..., gt=0)
    currency: str = Field("", pattern=r"^(|[A-Za-z]{3})$")
    method: str = Field("bank", max_length=32)
    account_info: str = Field("", max_length=512)
    note: str = Field("", max_length=255)


@router.get("/settlement")
async def erp_settlement_overview(auth: AuthContext = Depends(get_auth),
                                  db=Depends(get_db_erp)):
    """结算总览：可提现余额 + 累计销售/抽成/退款/提现 + 最近 20 条流水。"""
    tid = auth.tenant_id
    summary = await erp_order_client.settlement_summary(tid, db=db)
    ledger = await erp_order_client.settlement_ledger(tid, limit=20, db=db)
    shop = await platform_client.seller_shop_by_tenant(tid, db=db)
    return {
        **summary,
        "commission_rate_bps": int(shop.get("commission_rate_bps", 0))
        if shop.get("exists") else 0,
        "recent": ledger.get("entries", []),
    }


@router.get("/settlement/ledger")
async def erp_settlement_ledger(entry_type: str = "",
                                page: int = Query(1, ge=1),
                                page_size: int = Query(50, ge=1, le=200),
                                auth: AuthContext = Depends(get_auth),
                                db=Depends(get_db_erp)):
    """结算台账流水（分页，可按类型过滤）。"""
    data = await erp_order_client.settlement_ledger(
        auth.tenant_id, entry_type=entry_type, limit=page_size, db=db)
    entries = data.get("entries", [])
    return {"total": len(entries), "page": page, "page_size": page_size,
            "entries": entries}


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
    from MAPstore.core.security import allow
    if not allow(f"income_report:{auth.tenant_id}", limit=60):
        from fastapi import HTTPException
        raise HTTPException(429, "请求过于频繁，请稍后再试")
    rep = await erp_order_client.settlement_report(
        auth.tenant_id, period=period or "month", from_date=from_date,
        to_date=to_date, preset=preset, currency=currency,
        limit=limit, offset=offset, db=db)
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
        fmt, a, d), dimensions=("tenant", "env", "day"))


@router.get("/payouts")
async def erp_list_payouts(auth: AuthContext = Depends(get_auth),
                           db=Depends(get_db_erp)):
    """本商家提现单列表。"""
    data = await erp_order_client.payouts(auth.tenant_id, limit=100, db=db)
    return {"payouts": [_payout_public(p) for p in data.get("payouts", [])]}


@router.post("/payouts")
async def erp_request_payout(body: PayoutRequestIn,
                             auth: AuthContext = Depends(_erp_operator),
                             db=Depends(get_db_erp)):
    """提现申请：校验可提现余额 → 建单并冻结金额。"""
    shop = await platform_client.seller_shop_by_tenant(auth.tenant_id, db=db)
    if not shop.get("exists") or shop.get("status") != "active":
        raise HTTPException(400, "shop must be active to request payout")
    data = await erp_order_client.request_payout(
        auth.tenant_id, {"amount_cents": body.amount_cents,
                         "currency": body.currency.upper(),
                         "method": body.method, "account_info": body.account_info,
                         "note": body.note}, db=db)
    record_audit(db, auth, action="settlement.payout.request",
                 entity_type="seller_payout", entity_id=data.get("payout", {}).get("id", ""),
                 after={"amount_cents": body.amount_cents,
                        "currency": body.currency.upper()})
    await db.commit()
    return {"ok": True, "payout": _payout_public(data.get("payout", {}))}


# ============================================================
# 14. CRM（跨境 B2B 客户管理 + Agent 智能）
# ============================================================
class CrmContactIn(BaseModel):
    name: str = Field(default="", max_length=128)
    company: str = Field(default="", max_length=160)
    email: str = Field(default="", max_length=255)
    phone: str = Field(default="", max_length=64)
    country: str = Field(default="", max_length=64)
    language: str = Field(default="en", max_length=16)
    timezone: str = Field(default="UTC", max_length=48)
    currency: str = Field(default="USD", max_length=8)
    tags: list[str] = Field(default_factory=list)
    segment: str = Field(default="", max_length=48)
    status: str = Field(default="lead", max_length=24)
    account_id: str = Field(default="", max_length=36)
    lead_source: str = Field(default="", max_length=48)
    owner_id: str = Field(default="", max_length=36)
    lifecycle_stage: Literal["lead", "marketing_qualified", "sales_qualified", "customer", "evangelist"] = "lead"
    custom_fields: dict = Field(default_factory=dict)
    note: str = Field(default="", max_length=10000)

    @field_validator("currency")
    @classmethod
    def valid_currency(cls, v):
        v = v.upper().strip()
        if not re.fullmatch(r"[A-Z]{3}", v):
            raise ValueError("currency must be a 3-letter ISO code")
        return v

    @field_validator("email")
    @classmethod
    def normalize_email(cls, v):
        value = (v or "").strip().lower()
        if value and ("@" not in value or len(value) > 255):
            raise ValueError("email must be valid")
        return value


class CrmContactMergeIn(BaseModel):
    secondary_id: str = Field(min_length=1, max_length=36)


CRM_DEAL_STAGES = ("qualification", "discovery", "proposal", "negotiation", "closed_won", "closed_lost")
CRM_DEAL_REASONS = ("", "price", "timing", "competition", "no_budget", "not_fit", "other")
CRM_DEAL_STAGE_DEFAULTS = {
    "qualification": {"probability_bps": 1000, "forecast_category": "pipeline"},
    "discovery": {"probability_bps": 2500, "forecast_category": "pipeline"},
    "proposal": {"probability_bps": 5000, "forecast_category": "best_case"},
    "negotiation": {"probability_bps": 7500, "forecast_category": "commit"},
}
CRM_PIPELINE_DEFAULT_NAME = "Sales pipeline"
CRM_PIPELINE_DEFAULT_STAGES = (
    {"key": "qualification", "name": "Qualification", "sort_order": 10,
     "probability_bps": 1000, "forecast_category": "pipeline", "closed_state": "open"},
    {"key": "discovery", "name": "Discovery", "sort_order": 20,
     "probability_bps": 2500, "forecast_category": "pipeline", "closed_state": "open"},
    {"key": "proposal", "name": "Proposal", "sort_order": 30,
     "probability_bps": 5000, "forecast_category": "best_case", "closed_state": "open"},
    {"key": "negotiation", "name": "Negotiation", "sort_order": 40,
     "probability_bps": 7500, "forecast_category": "commit", "closed_state": "open"},
    {"key": "closed_won", "name": "Closed won", "sort_order": 50,
     "probability_bps": 10000, "forecast_category": "closed", "closed_state": "won"},
    {"key": "closed_lost", "name": "Closed lost", "sort_order": 60,
     "probability_bps": 0, "forecast_category": "omitted", "closed_state": "lost"},
)

class CrmAccountIn(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    domain: str = Field(default="", max_length=255)
    industry: str = Field(default="", max_length=96)
    country: str = Field(default="", max_length=64)
    owner_id: str = Field(default="", max_length=36)
    note: str = Field(default="", max_length=10000)


class CrmPipelineIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    is_default: bool = False
    sort_order: int = Field(default=0, ge=0, le=2_147_483_647)

    @field_validator("name")
    @classmethod
    def valid_name(cls, value):
        value = value.strip()
        if not value:
            raise ValueError("pipeline name is required")
        return value


class CrmPipelineStageIn(BaseModel):
    key: str = Field(min_length=1, max_length=32)
    name: str = Field(min_length=1, max_length=128)
    sort_order: int = Field(default=0, ge=0, le=2_147_483_647)
    probability_bps: int = Field(default=0, ge=0, le=10000)
    forecast_category: Literal["pipeline", "best_case", "commit", "closed", "omitted"] = "pipeline"
    is_closed: bool = False
    closed_state: Literal["open", "won", "lost"] = "open"

    @field_validator("key")
    @classmethod
    def valid_key(cls, value):
        value = value.strip().lower()
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", value):
            raise ValueError("stage key must contain only lowercase letters, numbers, _ or -")
        return value

    @field_validator("name")
    @classmethod
    def valid_name(cls, value):
        value = value.strip()
        if not value:
            raise ValueError("stage name is required")
        return value

    @model_validator(mode="after")
    def validate_closed_state(self):
        if self.is_closed != (self.closed_state != "open"):
            raise ValueError("is_closed must match closed_state")
        if self.closed_state == "won" and (self.probability_bps != 10000 or self.forecast_category != "closed"):
            raise ValueError("won stage requires probability 10000 and closed forecast")
        if self.closed_state == "lost" and (self.probability_bps != 0 or self.forecast_category != "omitted"):
            raise ValueError("lost stage requires probability 0 and omitted forecast")
        return self

class CrmDealIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    account_id: str = Field(default="", max_length=36)
    contact_id: str = Field(default="", max_length=36)
    pipeline_id: str | None = Field(default=None, max_length=36)
    stage: str | None = Field(default=None, max_length=32)
    amount_cents: int = Field(default=0, ge=0, le=2_147_483_647)
    probability_bps: int | None = Field(default=None, ge=0, le=10000)
    forecast_category: Literal["pipeline", "best_case", "commit", "closed", "omitted"] | None = None
    currency: str = "USD"
    expected_close_at: str | None = None
    outcome_reason: str = Field(default="", max_length=255)
    owner_id: str = Field(default="", max_length=36)
    note: str = Field(default="", max_length=10000)

    @field_validator("currency")
    @classmethod
    def deal_currency(cls, v):
        v = v.upper().strip()
        if not re.fullmatch(r"[A-Z]{3}", v):
            raise ValueError("currency must be a 3-letter ISO code")
        return v

    @field_validator("outcome_reason")
    @classmethod
    def deal_reason(cls, v):
        if v not in CRM_DEAL_REASONS:
            raise ValueError("invalid outcome reason")
        return v

    @field_validator("expected_close_at")
    @classmethod
    def valid_close_date(cls, v):
        if v:
            try: datetime.fromisoformat(v)
            except ValueError: raise ValueError("expected_close_at must be ISO datetime")
        return v

class CrmInteractionIn(BaseModel):
    contact_id: str = Field(min_length=1, max_length=36)
    channel: str = Field(default="note", max_length=24)
    direction: str = Field(default="out", max_length=16)
    summary: str = Field(default="", max_length=10000)
    sentiment: str = Field(default="", max_length=16)
    occurred_at: str | None = Field(default=None, max_length=64)
    source: str = Field(default="", max_length=32)
    external_id: str | None = Field(default=None, max_length=128)

    @field_validator("external_id")
    @classmethod
    def normalize_external_id(cls, value):
        value = value.strip() if value else None
        return value or None


class CrmInteractionCorrectionIn(BaseModel):
    summary: str = Field(default="", max_length=10000)
    channel: str = Field(default="note", max_length=24)
    direction: str = Field(default="out", max_length=16)
    sentiment: str = Field(default="", max_length=16)
    occurred_at: str | None = Field(default=None, max_length=64)
    source: str = Field(default="", max_length=32)
    external_id: str | None = Field(default=None, max_length=128)

    @field_validator("external_id")
    @classmethod
    def normalize_external_id(cls, value):
        value = value.strip() if value else None
        return value or None


class CrmTaskIn(BaseModel):
    contact_id: str = Field(min_length=1, max_length=36)
    task_type: str = Field(default="follow_up", max_length=32)
    priority: Literal["high", "normal", "low"] = "normal"
    due_at: str | None = Field(default=None, max_length=64)
    note: str = Field(default="", max_length=4000)


class CrmTaskUpdate(BaseModel):
    """运营台编辑任务时允许的字段白名单。"""
    contact_id: str | None = Field(default=None, min_length=1, max_length=36)
    task_type: str | None = Field(default=None, max_length=32)
    priority: Literal["high", "normal", "low"] | None = None
    due_at: str | None = Field(default=None, max_length=64)
    done: bool | None = None
    note: str | None = Field(default=None, max_length=4000)

    @model_validator(mode="after")
    def reject_null_required_fields(self):
        for field in ("contact_id", "task_type", "priority", "done", "note"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self


class CrmTaskBulkUpdate(BaseModel):
    task_ids: list[str] = Field(min_length=1, max_length=100)
    done: bool

    @model_validator(mode="after")
    def valid_ids(self):
        if len(set(self.task_ids)) != len(self.task_ids):
            raise ValueError("task_ids must be unique")
        if any(len(task_id) > 36 for task_id in self.task_ids):
            raise ValueError("task_id is too long")
        return self


class CrmContactBulkUpdate(BaseModel):
    """联系人批量运营更新；只暴露经过校验的 CRM 字段。"""
    contact_ids: list[str] = Field(min_length=1, max_length=100)
    owner_id: str | None = Field(default=None, max_length=36)
    lifecycle_stage: Literal["lead", "marketing_qualified", "sales_qualified", "customer", "evangelist"] | None = None
    tags: list[str] | None = Field(default=None, max_length=50)
    tag_operation: Literal["add", "remove", "replace"] = "add"
    custom_fields: dict | None = None

    @model_validator(mode="after")
    def require_update(self):
        if (self.owner_id is None and self.lifecycle_stage is None
                and self.tags is None and self.custom_fields is None):
            raise ValueError("at least one update field is required")
        if len(set(self.contact_ids)) != len(self.contact_ids):
            raise ValueError("contact_ids must be unique")
        if any(len(contact_id) > 36 for contact_id in self.contact_ids):
            raise ValueError("contact_id is too long")
        if any(len(tag) > 64 for tag in (self.tags or [])):
            raise ValueError("tag is too long")
        return self


CRM_PROPERTY_TYPES = ("text", "number", "date", "boolean", "select")
CRM_PROPERTY_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
CRM_PROPERTY_RESERVED_KEYS = {
    "id", "name", "company", "email", "phone", "status", "tags",
    "segment", "owner_id", "lifecycle_stage", "custom_fields",
}


class CrmPropertyDefinitionIn(BaseModel):
    key: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=128)
    type: Literal["text", "number", "date", "boolean", "select"] = "text"
    options: list[str] = Field(default_factory=list, max_length=100)
    required: bool = False
    status: Literal["active", "archived"] = "active"
    sort: int = Field(default=0, ge=0, le=100000)

    @field_validator("key")
    @classmethod
    def valid_property_key(cls, value):
        value = value.strip().lower()
        if not CRM_PROPERTY_KEY_RE.fullmatch(value) or value in CRM_PROPERTY_RESERVED_KEYS:
            raise ValueError("key must be lowercase snake_case and not a reserved field")
        return value

    @field_validator("options")
    @classmethod
    def valid_options(cls, value):
        cleaned = list(dict.fromkeys(item.strip() for item in value if item.strip()))
        if any(len(item) > 128 for item in cleaned):
            raise ValueError("property option is too long")
        return cleaned

    @model_validator(mode="after")
    def validate_select_options(self):
        if self.type == "select" and not self.options:
            raise ValueError("select property requires options")
        if self.type != "select" and self.options:
            raise ValueError("options are only supported for select properties")
        return self


class CrmSavedViewIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    filters: dict = Field(default_factory=dict)
    columns: list[str] = Field(default_factory=list, max_length=100)
    sort: list[dict] = Field(default_factory=list, max_length=10)
    status: Literal["active", "archived"] = "active"


_CRM_IMPORT_MAX_ROWS = 5_000
_CRM_IMPORT_MAX_BYTES = 5 * 1024 * 1024
_CRM_IMPORT_ERROR_LIMIT = 50
_CRM_IMPORT_COLUMNS = {
    "name", "company", "email", "phone", "country", "language", "timezone",
    "currency", "tags", "custom_fields", "segment", "status", "account_id", "lead_source",
    "owner_id", "lifecycle_stage", "note",
    # Read-only columns emitted by the export endpoint are accepted for a
    # round-trip and intentionally ignored by CrmContactIn.
    "id", "order_count", "lifetime_value_cents", "last_order_at",
    "created_at", "updated_at",
}


class CrmEnrichIn(BaseModel):
    orders_summary: str = ""


class CrmDraftIn(BaseModel):
    context: str = ""
    lang: str = ""


def _account_public(a: CrmAccount) -> dict:
    return {"id": a.id, "name": a.name, "domain": a.domain, "industry": a.industry,
            "country": a.country, "owner_id": a.owner_id, "note": a.note,
            "archived_at": a.archived_at.isoformat() if a.archived_at else None,
            "created_at": a.created_at.isoformat(), "updated_at": a.updated_at.isoformat()}


def _deal_public(d: CrmDeal) -> dict:
    return {"id": d.id, "name": d.name, "account_id": d.account_id, "contact_id": d.contact_id,
            "pipeline_id": d.pipeline_id, "stage": d.stage, "amount_cents": d.amount_cents, "currency": d.currency,
            "probability_bps": d.probability_bps, "forecast_category": d.forecast_category,
            "expected_close_at": d.expected_close_at.isoformat() if d.expected_close_at else None,
            "outcome_reason": d.outcome_reason, "owner_id": d.owner_id, "note": d.note,
            "archived_at": d.archived_at.isoformat() if d.archived_at else None,
            "created_at": d.created_at.isoformat(), "updated_at": d.updated_at.isoformat()}


def _crm_stage_public(stage: CrmPipelineStage) -> dict:
    return {"id": stage.id, "pipeline_id": stage.pipeline_id, "key": stage.key,
            "name": stage.name, "sort_order": stage.sort_order,
            "probability_bps": stage.probability_bps,
            "forecast_category": stage.forecast_category,
            "is_closed": stage.is_closed, "closed_state": stage.closed_state,
            "archived_at": stage.archived_at.isoformat() if stage.archived_at else None,
            "created_at": stage.created_at.isoformat(),
            "updated_at": stage.updated_at.isoformat()}


def _crm_pipeline_public(pipeline: CrmPipeline, stages: list[CrmPipelineStage] | None = None) -> dict:
    return {"id": pipeline.id, "name": pipeline.name, "is_default": pipeline.is_default,
            "sort_order": pipeline.sort_order,
            "archived_at": pipeline.archived_at.isoformat() if pipeline.archived_at else None,
            "created_at": pipeline.created_at.isoformat(),
            "updated_at": pipeline.updated_at.isoformat(),
            "stages": [_crm_stage_public(stage) for stage in (stages or [])]}


async def _crm_default_pipeline(db, tid: str) -> CrmPipeline:
    """Return (and lazily create) the tenant's default pipeline."""
    pipeline = await db.scalar(select(CrmPipeline).where(
        CrmPipeline.tenant_id == tid, CrmPipeline.is_default.is_(True),
        CrmPipeline.archived_at.is_(None)).order_by(CrmPipeline.sort_order.asc(),
                                                     CrmPipeline.id.asc()))
    if not pipeline:
        pipeline = await db.scalar(select(CrmPipeline).where(
            CrmPipeline.tenant_id == tid, CrmPipeline.archived_at.is_(None)).order_by(
                CrmPipeline.sort_order.asc(), CrmPipeline.id.asc()))
    if pipeline:
        pipeline.is_default = True
        pipeline.updated_at = _now()
    else:
        candidate = CrmPipeline(
            tenant_id=tid, name=CRM_PIPELINE_DEFAULT_NAME,
            is_default=True, sort_order=0)
        try:
            async with db.begin_nested():
                db.add(candidate)
                await db.flush()
            pipeline = candidate
        except IntegrityError:
            # The partial unique index is the authority when two first-use
            # requests race for one tenant. The winner is safe to reuse.
            pipeline = await db.scalar(select(CrmPipeline).where(
                CrmPipeline.tenant_id == tid,
                CrmPipeline.is_default.is_(True),
                CrmPipeline.archived_at.is_(None)).order_by(
                    CrmPipeline.sort_order.asc(), CrmPipeline.id.asc()))
            if not pipeline:
                raise HTTPException(409, "default pipeline creation conflict")
    stage_exists = await db.scalar(select(CrmPipelineStage.id).where(
        CrmPipelineStage.tenant_id == tid, CrmPipelineStage.pipeline_id == pipeline.id,
        CrmPipelineStage.archived_at.is_(None)).limit(1))
    if not stage_exists:
        try:
            async with db.begin_nested():
                for spec in CRM_PIPELINE_DEFAULT_STAGES:
                    db.add(CrmPipelineStage(
                        tenant_id=tid, pipeline_id=pipeline.id,
                        is_closed=spec["closed_state"] != "open", **spec))
                await db.flush()
        except IntegrityError:
            # Another request completed the same deterministic default stage
            # set. Anything short of that remains a real conflict.
            stage_exists = await db.scalar(select(CrmPipelineStage.id).where(
                CrmPipelineStage.tenant_id == tid,
                CrmPipelineStage.pipeline_id == pipeline.id,
                CrmPipelineStage.archived_at.is_(None)).limit(1))
            if not stage_exists:
                raise HTTPException(409, "default pipeline stage conflict")
    await db.flush()
    return pipeline


async def _crm_pipeline(db, tid: str, pipeline_id: str, *, allow_archived: bool = False) -> CrmPipeline:
    pipeline = await db.scalar(select(CrmPipeline).where(
        CrmPipeline.id == pipeline_id, CrmPipeline.tenant_id == tid))
    if not pipeline:
        raise HTTPException(400, "pipeline not found")
    if pipeline.archived_at is not None and not allow_archived:
        raise HTTPException(409, "pipeline is archived")
    return pipeline


async def _crm_pipeline_stage(db, tid: str, pipeline_id: str, key: str,
                              *, allow_archived: bool = False) -> CrmPipelineStage:
    stage = await db.scalar(select(CrmPipelineStage).where(
        CrmPipelineStage.tenant_id == tid, CrmPipelineStage.pipeline_id == pipeline_id,
        CrmPipelineStage.key == key))
    if not stage:
        raise HTTPException(422, "stage is not valid for this pipeline")
    if stage.archived_at is not None and not allow_archived:
        raise HTTPException(409, "stage is archived")
    return stage


async def _crm_account(db, tid: str, account_id: str, *, allow_archived: bool = False):
    if not account_id:
        return None
    row = await db.scalar(select(CrmAccount).where(CrmAccount.id == account_id,
                                                   CrmAccount.tenant_id == tid))
    if not row:
        raise HTTPException(400, "account not found")
    if row.archived_at is not None and not allow_archived:
        raise HTTPException(409, "account is archived")
    return row


async def _crm_contact(db, tid: str, contact_id: str, *, allow_archived: bool = False):
    if not contact_id:
        return None
    row = await db.scalar(select(CrmContact).where(CrmContact.id == contact_id,
                                                   CrmContact.tenant_id == tid)
                          .with_for_update())
    if not row:
        raise HTTPException(400, "contact not found")
    if row.merged_into_id:
        raise HTTPException(409, "contact has been merged")
    if row.archived_at is not None and not allow_archived:
        raise HTTPException(409, "contact is archived")
    return row


def _crm_require_active(row, label: str):
    if getattr(row, "merged_into_id", None):
        raise HTTPException(409, f"{label} has been merged")
    if row.archived_at is not None:
        raise HTTPException(409, f"{label} is archived")
    return row


@router.get("/crm/accounts")
async def crm_list_accounts(search: str = "", include_archived: bool = False,
                            page: int = Query(1, ge=1),
                            page_size: int = Query(50, ge=1, le=200),
                            auth: AuthContext = Depends(_erp_operator), db=Depends(get_db_erp)):
    stmt = select(CrmAccount).where(CrmAccount.tenant_id == auth.tenant_id)
    if not include_archived:
        stmt = stmt.where(CrmAccount.archived_at.is_(None))
    if search:
        stmt = stmt.where(CrmAccount.name.ilike(f"%{search}%"))
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = (await db.scalars(stmt.order_by(CrmAccount.name.asc(), CrmAccount.id.asc())
                             .offset((page - 1) * page_size).limit(page_size))).all()
    return {"total": int(total or 0), "page": page, "page_size": page_size,
            "accounts": [_account_public(a) for a in rows]}


@router.post("/crm/accounts")
async def crm_create_account(body: CrmAccountIn, auth: AuthContext = Depends(_erp_admin), db=Depends(get_db_erp)):
    exists = await db.scalar(select(CrmAccount).where(CrmAccount.tenant_id == auth.tenant_id, CrmAccount.name == body.name))
    if exists:
        raise HTTPException(409, "account already exists")
    a = CrmAccount(tenant_id=auth.tenant_id, **body.model_dump())
    db.add(a); await db.flush()
    record_audit(db, auth, action="crm.account.create", entity_type="crm_account",
                 entity_id=a.id, after={"name": a.name})
    await db.commit(); await db.refresh(a)
    return {"ok": True, "account": _account_public(a)}


@router.post("/crm/accounts/{account_id}/archive")
async def crm_archive_account(account_id: str, auth: AuthContext = Depends(_erp_admin), db=Depends(get_db_erp)):
    a = await db.scalar(select(CrmAccount).where(CrmAccount.id == account_id, CrmAccount.tenant_id == auth.tenant_id))
    if not a: raise HTTPException(404, "account not found")
    active_contact = await db.scalar(select(CrmContact.id).where(
        CrmContact.tenant_id == auth.tenant_id, CrmContact.account_id == account_id,
        CrmContact.archived_at.is_(None)).limit(1))
    active_deal = await db.scalar(select(CrmDeal.id).where(
        CrmDeal.tenant_id == auth.tenant_id, CrmDeal.account_id == account_id,
        CrmDeal.archived_at.is_(None)).limit(1))
    if active_contact or active_deal:
        raise HTTPException(409, "account has active contacts or deals; migrate or archive them first")
    if a.archived_at is None:
        a.archived_at = _now(); a.updated_at = _now()
    record_audit(db, auth, action="crm.account.archive", entity_type="crm_account",
                 entity_id=a.id, after={"archived_at": a.archived_at.isoformat()})
    await db.commit(); await db.refresh(a)
    return {"ok": True, "account": _account_public(a)}


@router.post("/crm/accounts/{account_id}/restore")
async def crm_restore_account(account_id: str, auth: AuthContext = Depends(_erp_admin), db=Depends(get_db_erp)):
    a = await db.scalar(select(CrmAccount).where(CrmAccount.id == account_id, CrmAccount.tenant_id == auth.tenant_id))
    if not a: raise HTTPException(404, "account not found")
    a.archived_at = None; a.updated_at = _now()
    record_audit(db, auth, action="crm.account.restore", entity_type="crm_account",
                 entity_id=a.id, after={"archived_at": None})
    await db.commit(); await db.refresh(a)
    return {"ok": True, "account": _account_public(a)}

@router.get("/crm/accounts/{account_id}")
async def crm_get_account(account_id: str,
                           contacts_page: int = Query(1, ge=1),
                           contacts_page_size: int = Query(50, ge=1, le=200),
                           deals_page: int = Query(1, ge=1),
                           deals_page_size: int = Query(50, ge=1, le=200),
                           auth: AuthContext = Depends(_erp_operator), db=Depends(get_db_erp)):
    a = await db.scalar(select(CrmAccount).where(CrmAccount.id == account_id, CrmAccount.tenant_id == auth.tenant_id))
    if not a: raise HTTPException(404, "account not found")
    # Detail remains backward compatible while allowing independently paged
    # related collections through query parameters.
    contacts = select(CrmContact).where(CrmContact.tenant_id == auth.tenant_id,
                                        CrmContact.account_id == account_id,
                                        CrmContact.archived_at.is_(None))
    deals = select(CrmDeal).where(CrmDeal.tenant_id == auth.tenant_id,
                                  CrmDeal.account_id == account_id,
                                  CrmDeal.archived_at.is_(None))
    contacts_total = await db.scalar(select(func.count()).select_from(contacts.subquery()))
    deals_total = await db.scalar(select(func.count()).select_from(deals.subquery()))
    contact_rows = (await db.scalars(contacts.order_by(CrmContact.name.asc(), CrmContact.id.asc())
                                     .offset((contacts_page - 1) * contacts_page_size).limit(contacts_page_size))).all()
    deal_rows = (await db.scalars(deals.order_by(CrmDeal.updated_at.desc(), CrmDeal.id.asc())
                                  .offset((deals_page - 1) * deals_page_size).limit(deals_page_size))).all()
    return {"account": _account_public(a), "contacts": [_contact_public(c) for c in contact_rows],
            "contacts_total": int(contacts_total or 0), "contacts_page": contacts_page,
            "contacts_page_size": contacts_page_size, "deals": [_deal_public(d) for d in deal_rows],
            "deals_total": int(deals_total or 0), "deals_page": deals_page,
            "deals_page_size": deals_page_size}


@router.put("/crm/accounts/{account_id}")
async def crm_update_account(account_id: str, body: CrmAccountIn, auth: AuthContext = Depends(_erp_admin), db=Depends(get_db_erp)):
    a = await db.scalar(select(CrmAccount).where(CrmAccount.id == account_id, CrmAccount.tenant_id == auth.tenant_id))
    if not a: raise HTTPException(404, "account not found")
    _crm_require_active(a, "account")
    duplicate = await db.scalar(select(CrmAccount.id).where(
        CrmAccount.tenant_id == auth.tenant_id,
        CrmAccount.name == body.name, CrmAccount.id != account_id))
    if duplicate: raise HTTPException(409, "account already exists")
    before = {k: _crm_audit_value(getattr(a, k)) for k in body.model_fields}
    for k, v in body.model_dump().items(): setattr(a, k, v)
    a.updated_at = _now()
    record_audit(db, auth, action="crm.account.update", entity_type="crm_account",
                 entity_id=a.id, before=before, after={k: _crm_audit_value(getattr(a, k)) for k in body.model_fields})
    await db.commit(); await db.refresh(a)
    return {"ok": True, "account": _account_public(a)}


@router.get("/crm/pipelines")
async def crm_list_pipelines(include_archived: bool = False,
                             page: int = Query(1, ge=1),
                             page_size: int = Query(50, ge=1, le=200),
                             auth: AuthContext = Depends(_erp_operator), db=Depends(get_db_erp)):
    await _crm_default_pipeline(db, auth.tenant_id)
    stmt = select(CrmPipeline).where(CrmPipeline.tenant_id == auth.tenant_id)
    if not include_archived:
        stmt = stmt.where(CrmPipeline.archived_at.is_(None))
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    pipelines = (await db.scalars(stmt.order_by(CrmPipeline.sort_order.asc(),
                                                  CrmPipeline.name.asc(),
                                                  CrmPipeline.id.asc())
                                  .offset((page - 1) * page_size).limit(page_size))).all()
    result = []
    for pipeline in pipelines:
        stages = (await db.scalars(select(CrmPipelineStage).where(
            CrmPipelineStage.tenant_id == auth.tenant_id,
            CrmPipelineStage.pipeline_id == pipeline.id,
            *( [] if include_archived else [CrmPipelineStage.archived_at.is_(None)] )
        ).order_by(CrmPipelineStage.sort_order.asc(), CrmPipelineStage.key.asc(),
                   CrmPipelineStage.id.asc()))).all()
        result.append(_crm_pipeline_public(pipeline, stages))
    await db.commit()
    return {"total": int(total or 0), "page": page, "page_size": page_size,
            "pipelines": result}


@router.post("/crm/pipelines")
async def crm_create_pipeline(body: CrmPipelineIn,
                              auth: AuthContext = Depends(_erp_admin), db=Depends(get_db_erp)):
    duplicate = await db.scalar(select(CrmPipeline.id).where(
        CrmPipeline.tenant_id == auth.tenant_id, CrmPipeline.name == body.name,
        CrmPipeline.archived_at.is_(None)))
    if duplicate:
        raise HTTPException(409, "pipeline already exists")
    if body.is_default:
        await db.execute(update(CrmPipeline).where(
            CrmPipeline.tenant_id == auth.tenant_id).values(is_default=False))
    pipeline = CrmPipeline(tenant_id=auth.tenant_id, **body.model_dump())
    db.add(pipeline)
    try:
        await db.flush()
        for spec in CRM_PIPELINE_DEFAULT_STAGES:
            db.add(CrmPipelineStage(
                tenant_id=auth.tenant_id, pipeline_id=pipeline.id,
                is_closed=spec["closed_state"] != "open", **spec))
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "pipeline name or default conflicts") from exc
    record_audit(db, auth, action="crm.pipeline.create", entity_type="crm_pipeline",
                 entity_id=pipeline.id, after={"name": pipeline.name})
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "pipeline creation conflicts") from exc
    await db.refresh(pipeline)
    return {"ok": True, "pipeline": _crm_pipeline_public(pipeline)}


@router.put("/crm/pipelines/{pipeline_id}")
async def crm_update_pipeline(pipeline_id: str, body: CrmPipelineIn,
                              auth: AuthContext = Depends(_erp_admin), db=Depends(get_db_erp)):
    pipeline = await _crm_pipeline(db, auth.tenant_id, pipeline_id)
    duplicate = await db.scalar(select(CrmPipeline.id).where(
        CrmPipeline.tenant_id == auth.tenant_id, CrmPipeline.name == body.name,
        CrmPipeline.id != pipeline_id, CrmPipeline.archived_at.is_(None)))
    if duplicate:
        raise HTTPException(409, "pipeline already exists")
    before = {"name": pipeline.name, "is_default": pipeline.is_default,
              "sort_order": pipeline.sort_order}
    if body.is_default:
        await db.execute(update(CrmPipeline).where(
            CrmPipeline.tenant_id == auth.tenant_id,
            CrmPipeline.id != pipeline_id).values(is_default=False))
    elif pipeline.is_default:
        # A tenant must always retain an active default pipeline.
        body = body.model_copy(update={"is_default": True})
    for key, value in body.model_dump().items():
        setattr(pipeline, key, value)
    pipeline.updated_at = _now()
    record_audit(db, auth, action="crm.pipeline.update", entity_type="crm_pipeline",
                 entity_id=pipeline.id,
                 before=before,
                 after={"name": pipeline.name, "is_default": pipeline.is_default,
                        "sort_order": pipeline.sort_order})
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "pipeline update conflicts") from exc
    await db.refresh(pipeline)
    return {"ok": True, "pipeline": _crm_pipeline_public(pipeline)}


@router.delete("/crm/pipelines/{pipeline_id}")
async def crm_delete_pipeline(pipeline_id: str,
                              auth: AuthContext = Depends(_erp_admin), db=Depends(get_db_erp)):
    pipeline = await _crm_pipeline(db, auth.tenant_id, pipeline_id)
    if pipeline.is_default:
        raise HTTPException(409, "default pipeline cannot be deleted")
    linked = await db.scalar(select(CrmDeal.id).where(
        CrmDeal.tenant_id == auth.tenant_id, CrmDeal.pipeline_id == pipeline_id).limit(1))
    if linked:
        raise HTTPException(409, "pipeline has associated deals")
    historical = await db.scalar(select(CrmDealStageHistory.id).where(
        CrmDealStageHistory.tenant_id == auth.tenant_id,
        or_(CrmDealStageHistory.from_pipeline_id == pipeline_id,
            CrmDealStageHistory.to_pipeline_id == pipeline_id,
            CrmDealStageHistory.pipeline_id == pipeline_id)).limit(1))
    if historical:
        raise HTTPException(409, "pipeline is referenced by deal history")
    await db.execute(delete(CrmPipelineStage).where(
        CrmPipelineStage.tenant_id == auth.tenant_id,
        CrmPipelineStage.pipeline_id == pipeline_id))
    await db.delete(pipeline)
    record_audit(db, auth, action="crm.pipeline.delete", entity_type="crm_pipeline",
                 entity_id=pipeline_id, after={"deleted": True})
    await db.commit()
    return {"ok": True, "deleted_id": pipeline_id}


@router.get("/crm/pipelines/{pipeline_id}/stages")
async def crm_list_pipeline_stages(pipeline_id: str, include_archived: bool = False,
                                   page: int = Query(1, ge=1),
                                   page_size: int = Query(200, ge=1, le=200),
                                   auth: AuthContext = Depends(_erp_operator), db=Depends(get_db_erp)):
    await _crm_pipeline(db, auth.tenant_id, pipeline_id, allow_archived=include_archived)
    stmt = select(CrmPipelineStage).where(
        CrmPipelineStage.tenant_id == auth.tenant_id,
        CrmPipelineStage.pipeline_id == pipeline_id)
    if not include_archived:
        stmt = stmt.where(CrmPipelineStage.archived_at.is_(None))
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = (await db.scalars(stmt.order_by(CrmPipelineStage.sort_order.asc(),
                                            CrmPipelineStage.key.asc(),
                                            CrmPipelineStage.id.asc())
                             .offset((page - 1) * page_size).limit(page_size))).all()
    return {"total": int(total or 0), "page": page, "page_size": page_size,
            "stages": [_crm_stage_public(row) for row in rows]}


@router.post("/crm/pipelines/{pipeline_id}/stages")
async def crm_create_pipeline_stage(pipeline_id: str, body: CrmPipelineStageIn,
                                    auth: AuthContext = Depends(_erp_admin), db=Depends(get_db_erp)):
    await _crm_pipeline(db, auth.tenant_id, pipeline_id)
    duplicate = await db.scalar(select(CrmPipelineStage.id).where(
        CrmPipelineStage.tenant_id == auth.tenant_id,
        CrmPipelineStage.pipeline_id == pipeline_id,
        CrmPipelineStage.key == body.key))
    if duplicate:
        raise HTTPException(409, "stage already exists in pipeline")
    stage = CrmPipelineStage(tenant_id=auth.tenant_id, pipeline_id=pipeline_id,
                             **body.model_dump())
    db.add(stage)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "stage conflicts with the pipeline") from exc
    record_audit(db, auth, action="crm.pipeline_stage.create",
                 entity_type="crm_pipeline_stage", entity_id=stage.id,
                 after={"pipeline_id": pipeline_id, "key": stage.key,
                        "name": stage.name})
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "stage creation conflicts") from exc
    await db.refresh(stage)
    return {"ok": True, "stage": _crm_stage_public(stage)}


@router.put("/crm/pipelines/{pipeline_id}/stages/{stage_id}")
async def crm_update_pipeline_stage(pipeline_id: str, stage_id: str,
                                    body: CrmPipelineStageIn,
                                    auth: AuthContext = Depends(_erp_admin), db=Depends(get_db_erp)):
    await _crm_pipeline(db, auth.tenant_id, pipeline_id)
    stage = await db.scalar(select(CrmPipelineStage).where(
        CrmPipelineStage.id == stage_id, CrmPipelineStage.tenant_id == auth.tenant_id,
        CrmPipelineStage.pipeline_id == pipeline_id))
    if not stage:
        raise HTTPException(404, "stage not found")
    before = {"pipeline_id": stage.pipeline_id, "key": stage.key,
              "name": stage.name, "sort_order": stage.sort_order,
              "probability_bps": stage.probability_bps,
              "forecast_category": stage.forecast_category,
              "is_closed": stage.is_closed, "closed_state": stage.closed_state}
    linked = await db.scalar(select(CrmDeal.id).where(
        CrmDeal.tenant_id == auth.tenant_id, CrmDeal.pipeline_id == pipeline_id,
        CrmDeal.stage == stage.key).limit(1))
    if linked and (body.key != stage.key
                   or body.closed_state != stage.closed_state):
        raise HTTPException(
            409, "cannot change the key or closed state of a stage with associated deals")
    duplicate = await db.scalar(select(CrmPipelineStage.id).where(
        CrmPipelineStage.tenant_id == auth.tenant_id,
        CrmPipelineStage.pipeline_id == pipeline_id,
        CrmPipelineStage.key == body.key, CrmPipelineStage.id != stage_id))
    if duplicate:
        raise HTTPException(409, "stage already exists in pipeline")
    for key, value in body.model_dump().items():
        setattr(stage, key, value)
    stage.updated_at = _now()
    record_audit(db, auth, action="crm.pipeline_stage.update",
                 entity_type="crm_pipeline_stage", entity_id=stage.id,
                 before=before,
                 after={"pipeline_id": pipeline_id, "key": stage.key,
                        "name": stage.name, "sort_order": stage.sort_order,
                        "probability_bps": stage.probability_bps})
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "stage update conflicts") from exc
    await db.refresh(stage)
    return {"ok": True, "stage": _crm_stage_public(stage)}


@router.delete("/crm/pipelines/{pipeline_id}/stages/{stage_id}")
async def crm_delete_pipeline_stage(pipeline_id: str, stage_id: str,
                                    auth: AuthContext = Depends(_erp_admin), db=Depends(get_db_erp)):
    await _crm_pipeline(db, auth.tenant_id, pipeline_id)
    stage = await db.scalar(select(CrmPipelineStage).where(
        CrmPipelineStage.id == stage_id, CrmPipelineStage.tenant_id == auth.tenant_id,
        CrmPipelineStage.pipeline_id == pipeline_id))
    if not stage:
        raise HTTPException(404, "stage not found")
    linked = await db.scalar(select(CrmDeal.id).where(
        CrmDeal.tenant_id == auth.tenant_id, CrmDeal.pipeline_id == pipeline_id,
        CrmDeal.stage == stage.key).limit(1))
    if linked:
        raise HTTPException(409, "stage has associated deals")
    historical = await db.scalar(select(CrmDealStageHistory.id).where(
        CrmDealStageHistory.tenant_id == auth.tenant_id,
        or_(and_(CrmDealStageHistory.from_pipeline_id == pipeline_id,
                 CrmDealStageHistory.from_stage == stage.key),
            and_(CrmDealStageHistory.to_pipeline_id == pipeline_id,
                 CrmDealStageHistory.to_stage == stage.key),
            and_(CrmDealStageHistory.pipeline_id == pipeline_id,
                 CrmDealStageHistory.to_stage == stage.key))).limit(1))
    if historical:
        raise HTTPException(409, "stage is referenced by deal history")
    record_audit(db, auth, action="crm.pipeline_stage.delete",
                 entity_type="crm_pipeline_stage", entity_id=stage.id,
                 after={"pipeline_id": pipeline_id, "key": stage.key,
                        "deleted": True})
    await db.delete(stage); await db.commit()
    return {"ok": True, "deleted_id": stage_id}


@router.get("/crm/deals")
async def crm_list_deals(stage: str = "", owner_id: str = "", account_id: str = "", include_archived: bool = False,
                         pipeline_id: str = "",
                         page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200),
                         auth: AuthContext = Depends(_erp_operator), db=Depends(get_db_erp)):
    stmt = select(CrmDeal).where(CrmDeal.tenant_id == auth.tenant_id)
    if not include_archived:
        stmt = stmt.where(CrmDeal.archived_at.is_(None))
    if pipeline_id:
        await _crm_pipeline(db, auth.tenant_id, pipeline_id,
                             allow_archived=include_archived)
        stmt = stmt.where(CrmDeal.pipeline_id == pipeline_id)
    if stage:
        if pipeline_id:
            await _crm_pipeline_stage(db, auth.tenant_id, pipeline_id, stage,
                                      allow_archived=include_archived)
        stmt = stmt.where(CrmDeal.stage == stage)
    if owner_id: stmt = stmt.where(CrmDeal.owner_id == owner_id)
    if account_id: stmt = stmt.where(CrmDeal.account_id == account_id)
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = (await db.scalars(stmt.order_by(CrmDeal.updated_at.desc(), CrmDeal.id.asc())
                             .offset((page - 1) * page_size).limit(page_size))).all()
    return {"total": int(total or 0), "page": page, "page_size": page_size,
            "deals": [_deal_public(d) for d in rows]}


@router.post("/crm/deals")
async def crm_create_deal(body: CrmDealIn, auth: AuthContext = Depends(_erp_admin), db=Depends(get_db_erp)):
    await _crm_account(db, auth.tenant_id, body.account_id); await _crm_contact(db, auth.tenant_id, body.contact_id)
    pipeline = (await _crm_pipeline(db, auth.tenant_id, body.pipeline_id)
                if body.pipeline_id else await _crm_default_pipeline(db, auth.tenant_id))
    stage_key = body.stage
    if not stage_key:
        first_stage = (await db.scalars(select(CrmPipelineStage).where(
            CrmPipelineStage.tenant_id == auth.tenant_id,
            CrmPipelineStage.pipeline_id == pipeline.id,
            CrmPipelineStage.archived_at.is_(None),
            CrmPipelineStage.closed_state == "open").order_by(
                CrmPipelineStage.sort_order.asc(), CrmPipelineStage.key.asc(),
                CrmPipelineStage.id.asc()).limit(1))).first()
        if not first_stage:
            raise HTTPException(409, "pipeline has no active open stage")
        stage_key = first_stage.key
    stage = await _crm_pipeline_stage(db, auth.tenant_id, pipeline.id, stage_key)
    if stage.closed_state == "won":
        probability_bps, forecast_category = 10000, "closed"
    elif stage.closed_state == "lost":
        if not body.outcome_reason:
            raise HTTPException(422, "lost stages require outcome reason")
        probability_bps, forecast_category = 0, "omitted"
    else:
        probability_bps = (body.probability_bps if body.probability_bps is not None
                           else stage.probability_bps)
        forecast_category = (body.forecast_category if body.forecast_category is not None
                             else stage.forecast_category)
    values = body.model_dump(); due = values.pop("expected_close_at")
    values["pipeline_id"] = pipeline.id
    values["stage"] = stage.key
    values["probability_bps"] = probability_bps
    values["forecast_category"] = forecast_category
    values["expected_close_at"] = datetime.fromisoformat(due) if due else None
    d = CrmDeal(tenant_id=auth.tenant_id, **values); db.add(d); await db.flush()
    db.add(CrmDealStageHistory(
        tenant_id=auth.tenant_id, deal_id=d.id, pipeline_id=d.pipeline_id,
        from_pipeline_id="", to_pipeline_id=d.pipeline_id,
        to_stage=d.stage, changed_by=auth.user_id or ""))
    record_audit(db, auth, action="crm.deal.create", entity_type="crm_deal",
                 entity_id=d.id, after={"name": d.name, "pipeline_id": d.pipeline_id,
                                        "stage": d.stage})
    await db.commit(); await db.refresh(d)
    return {"ok": True, "deal": _deal_public(d)}


@router.put("/crm/deals/{deal_id}")
async def crm_update_deal(deal_id: str, body: CrmDealIn, auth: AuthContext = Depends(_erp_admin), db=Depends(get_db_erp)):
    d = await db.scalar(select(CrmDeal).where(CrmDeal.id == deal_id, CrmDeal.tenant_id == auth.tenant_id))
    if not d: raise HTTPException(404, "deal not found")
    _crm_require_active(d, "deal")
    old = d.stage
    old_pipeline_id = d.pipeline_id
    old_pipeline = await _crm_pipeline(db, auth.tenant_id, d.pipeline_id or "") if d.pipeline_id else await _crm_default_pipeline(db, auth.tenant_id)
    old_stage = await _crm_pipeline_stage(db, auth.tenant_id, old_pipeline.id, old,
                                          allow_archived=True)
    pipeline = (await _crm_pipeline(db, auth.tenant_id, body.pipeline_id)
                if body.pipeline_id else old_pipeline)
    stage_key = body.stage if body.stage is not None else old
    stage = await _crm_pipeline_stage(db, auth.tenant_id, pipeline.id, stage_key)
    if old_stage.closed_state != "open" and (pipeline.id != old_pipeline.id or stage.key != old):
        raise HTTPException(409, "closed deals must be reopened before changing stage")
    if stage.closed_state == "won":
        probability_bps, forecast_category = 10000, "closed"
    elif stage.closed_state == "lost":
        same_closed_stage = (pipeline.id == old_pipeline.id
                             and stage.key == old
                             and old_stage.closed_state == "lost")
        outcome_reason = body.outcome_reason or (
            d.outcome_reason if same_closed_stage else "")
        if not outcome_reason:
            raise HTTPException(422, "lost stages require outcome reason")
        probability_bps, forecast_category = 0, "omitted"
    else:
        probability_bps = (body.probability_bps if body.probability_bps is not None
                           else stage.probability_bps)
        forecast_category = (body.forecast_category if body.forecast_category is not None
                             else stage.forecast_category)
    await _crm_account(db, auth.tenant_id, body.account_id); await _crm_contact(db, auth.tenant_id, body.contact_id)
    before = {"name": d.name, "pipeline_id": d.pipeline_id, "stage": d.stage, "amount_cents": d.amount_cents,
              "probability_bps": d.probability_bps,
              "expected_close_at": d.expected_close_at.isoformat() if d.expected_close_at else None}
    values = body.model_dump(); due = values.pop("expected_close_at")
    values["pipeline_id"] = pipeline.id
    values["stage"] = stage.key
    values["probability_bps"] = probability_bps
    values["forecast_category"] = forecast_category
    if stage.closed_state == "lost":
        values["outcome_reason"] = outcome_reason
    values["expected_close_at"] = datetime.fromisoformat(due) if due else None
    for k, v in values.items(): setattr(d, k, v)
    if old != d.stage or old_pipeline_id != d.pipeline_id:
        db.add(CrmDealStageHistory(
            tenant_id=auth.tenant_id, deal_id=d.id,
            pipeline_id=d.pipeline_id,
            from_pipeline_id=old_pipeline_id or old_pipeline.id,
            to_pipeline_id=d.pipeline_id,
            from_stage=old, to_stage=d.stage,
            changed_by=auth.user_id or ""))
    d.updated_at = _now()
    record_audit(db, auth, action="crm.deal.update", entity_type="crm_deal",
                 entity_id=d.id, before=before,
                 after={"name": d.name, "pipeline_id": d.pipeline_id, "stage": d.stage, "amount_cents": d.amount_cents,
                        "probability_bps": d.probability_bps,
                        "expected_close_at": d.expected_close_at.isoformat() if d.expected_close_at else None})
    await db.commit(); await db.refresh(d)
    return {"ok": True, "deal": _deal_public(d)}


@router.post("/crm/deals/{deal_id}/archive")
async def crm_archive_deal(deal_id: str, auth: AuthContext = Depends(_erp_admin), db=Depends(get_db_erp)):
    d = await db.scalar(select(CrmDeal).where(CrmDeal.id == deal_id, CrmDeal.tenant_id == auth.tenant_id))
    if not d: raise HTTPException(404, "deal not found")
    d.archived_at = d.archived_at or _now(); d.updated_at = _now()
    record_audit(db, auth, action="crm.deal.archive", entity_type="crm_deal", entity_id=d.id,
                 after={"archived_at": d.archived_at.isoformat()})
    await db.commit(); await db.refresh(d)
    return {"ok": True, "deal": _deal_public(d)}


@router.post("/crm/deals/{deal_id}/restore")
async def crm_restore_deal(deal_id: str, auth: AuthContext = Depends(_erp_admin), db=Depends(get_db_erp)):
    d = await db.scalar(select(CrmDeal).where(CrmDeal.id == deal_id, CrmDeal.tenant_id == auth.tenant_id))
    if not d: raise HTTPException(404, "deal not found")
    pipeline = (await _crm_pipeline(db, auth.tenant_id, d.pipeline_id)
                if d.pipeline_id else await _crm_default_pipeline(db, auth.tenant_id))
    await _crm_pipeline_stage(db, auth.tenant_id, pipeline.id, d.stage)
    if not d.pipeline_id:
        d.pipeline_id = pipeline.id
    d.archived_at = None; d.updated_at = _now()
    record_audit(db, auth, action="crm.deal.restore", entity_type="crm_deal", entity_id=d.id,
                 after={"archived_at": None})
    await db.commit(); await db.refresh(d)
    return {"ok": True, "deal": _deal_public(d)}


class CrmDealReopenIn(BaseModel):
    stage: str | None = Field(default=None, max_length=32)


@router.post("/crm/deals/{deal_id}/reopen")
async def crm_reopen_deal(deal_id: str, body: CrmDealReopenIn = CrmDealReopenIn(), auth: AuthContext = Depends(_erp_admin), db=Depends(get_db_erp)):
    d = await db.scalar(select(CrmDeal).where(CrmDeal.id == deal_id, CrmDeal.tenant_id == auth.tenant_id))
    if not d: raise HTTPException(404, "deal not found")
    _crm_require_active(d, "deal")
    pipeline = (await _crm_pipeline(db, auth.tenant_id, d.pipeline_id)
                if d.pipeline_id else await _crm_default_pipeline(db, auth.tenant_id))
    current = await _crm_pipeline_stage(db, auth.tenant_id, pipeline.id, d.stage,
                                        allow_archived=True)
    if current.closed_state == "open":
        raise HTTPException(409, "only closed deals can be reopened")
    if not d.pipeline_id:
        d.pipeline_id = pipeline.id
    target_key = body.stage
    if not target_key:
        target = (await db.scalars(select(CrmPipelineStage).where(
            CrmPipelineStage.tenant_id == auth.tenant_id,
            CrmPipelineStage.pipeline_id == pipeline.id,
            CrmPipelineStage.archived_at.is_(None),
            CrmPipelineStage.closed_state == "open").order_by(
                CrmPipelineStage.sort_order.asc(), CrmPipelineStage.key.asc(),
                CrmPipelineStage.id.asc()).limit(1))).first()
        if not target:
            raise HTTPException(409, "pipeline has no open stage")
    else:
        target = await _crm_pipeline_stage(db, auth.tenant_id, pipeline.id, target_key)
    if target.closed_state != "open":
        raise HTTPException(422, "reopen target must be an open stage")
    before = {"pipeline_id": d.pipeline_id, "stage": d.stage,
              "probability_bps": d.probability_bps,
              "forecast_category": d.forecast_category}
    d.stage = target.key; d.probability_bps = target.probability_bps
    d.forecast_category = target.forecast_category; d.outcome_reason = ""; d.updated_at = _now()
    db.add(CrmDealStageHistory(tenant_id=auth.tenant_id, deal_id=d.id,
                               pipeline_id=d.pipeline_id,
                               from_pipeline_id=d.pipeline_id,
                               to_pipeline_id=d.pipeline_id,
                               from_stage=before["stage"], to_stage=d.stage,
                               changed_by=auth.user_id or ""))
    record_audit(db, auth, action="crm.deal.reopen", entity_type="crm_deal", entity_id=d.id,
                 before=before, after={"pipeline_id": d.pipeline_id,
                                       "stage": d.stage, "probability_bps": d.probability_bps,
                                       "forecast_category": d.forecast_category})
    await db.commit(); await db.refresh(d)
    return {"ok": True, "deal": _deal_public(d)}


@router.get("/crm/pipeline")
async def crm_pipeline(include_archived: bool = False, pipeline_id: str = "",
                       auth: AuthContext = Depends(_erp_operator), db=Depends(get_db_erp)):
    if pipeline_id:
        await _crm_pipeline(db, auth.tenant_id, pipeline_id,
                             allow_archived=include_archived)
    else:
        await _crm_default_pipeline(db, auth.tenant_id)
    filters = [CrmDeal.tenant_id == auth.tenant_id]
    if not include_archived:
        filters.append(CrmDeal.archived_at.is_(None))
    if pipeline_id:
        filters.append(CrmDeal.pipeline_id == pipeline_id)
    weighted = func.coalesce(func.sum(CrmDeal.amount_cents * CrmDeal.probability_bps), 0)
    stage_rows = (await db.execute(select(
        CrmDeal.pipeline_id, CrmDeal.stage, CrmDeal.currency, func.count(),
        func.coalesce(func.sum(CrmDeal.amount_cents), 0), weighted
    ).where(*filters).group_by(CrmDeal.pipeline_id, CrmDeal.stage,
                               CrmDeal.currency))).all()
    forecast_rows = (await db.execute(select(
        CrmDeal.forecast_category, CrmDeal.currency, func.count(),
        func.coalesce(func.sum(CrmDeal.amount_cents), 0), weighted
    ).where(*filters).group_by(
        CrmDeal.forecast_category, CrmDeal.currency))).all()
    currencies = sorted({str(row[2] or "UNKNOWN") for row in stage_rows}
                        | {str(row[1] or "UNKNOWN") for row in forecast_rows})
    pipeline_stmt = select(CrmPipeline).where(CrmPipeline.tenant_id == auth.tenant_id)
    if pipeline_id:
        pipeline_stmt = pipeline_stmt.where(CrmPipeline.id == pipeline_id)
    elif not include_archived:
        pipeline_stmt = pipeline_stmt.where(CrmPipeline.archived_at.is_(None))
    pipeline_rows = (await db.scalars(pipeline_stmt.order_by(
        CrmPipeline.sort_order.asc(), CrmPipeline.name.asc(), CrmPipeline.id.asc()))).all()
    stage_stmt = select(CrmPipelineStage).where(
        CrmPipelineStage.tenant_id == auth.tenant_id)
    if pipeline_id:
        stage_stmt = stage_stmt.where(CrmPipelineStage.pipeline_id == pipeline_id)
    if not include_archived:
        stage_stmt = stage_stmt.where(CrmPipelineStage.archived_at.is_(None))
    definition_rows = (await db.scalars(stage_stmt.order_by(
        CrmPipelineStage.pipeline_id.asc(), CrmPipelineStage.sort_order.asc(),
        CrmPipelineStage.key.asc(), CrmPipelineStage.id.asc()))).all()
    stage_keys = []
    for stage in definition_rows:
        if stage.key not in stage_keys:
            stage_keys.append(stage.key)
    # Preserve a visible bucket for a legacy stage even if its definition was
    # archived or an old database contained an unexpected value.
    for _, stage, *_ in stage_rows:
        if stage not in stage_keys:
            stage_keys.append(stage)
    pipeline_by_currency = {
        currency: {stage: {"count": 0, "amount_cents": 0,
                           "weighted_amount_cents": 0}
                   for stage in stage_keys}
        for currency in currencies
    }
    pipeline_by_pipeline = {
        row.id: {"pipeline": _crm_pipeline_public(
            row, [stage for stage in definition_rows if stage.pipeline_id == row.id]),
                 "by_currency": {}}
        for row in pipeline_rows
    }
    forecast_categories = ("pipeline", "best_case", "commit", "closed", "omitted")
    forecast_by_currency = {
        currency: {category: {"count": 0, "amount_cents": 0,
                              "weighted_amount_cents": 0}
                   for category in forecast_categories}
        for currency in currencies
    }
    for row_pipeline_id, stage, currency, count, amount, weighted_numerator in stage_rows:
        currency = str(currency or "UNKNOWN")
        if currency in pipeline_by_currency:
            bucket = pipeline_by_currency[currency][stage]
            bucket["count"] += int(count)
            bucket["amount_cents"] += int(amount or 0)
            bucket["weighted_amount_cents"] += int(weighted_numerator or 0) // 10000
            row_bucket = {
                "count": int(count), "amount_cents": int(amount or 0),
                "weighted_amount_cents": int(weighted_numerator or 0) // 10000}
            if row_pipeline_id in pipeline_by_pipeline:
                by_currency = pipeline_by_pipeline[row_pipeline_id]["by_currency"]
                by_currency.setdefault(currency, {key: {"count": 0, "amount_cents": 0,
                                                         "weighted_amount_cents": 0}
                                                   for key in stage_keys})
                by_currency[currency][stage] = row_bucket
    for category, currency, count, amount, weighted_numerator in forecast_rows:
        currency = str(currency or "UNKNOWN")
        if currency in forecast_by_currency and category in forecast_categories:
            forecast_by_currency[currency][category] = {
                "count": int(count), "amount_cents": int(amount or 0),
                "weighted_amount_cents": int(weighted_numerator or 0) // 10000}
    # Keep the original fields for existing clients. Amounts are only populated
    # when there is one currency; a mixed-currency response must not invent a
    # meaningless total. New clients should use the currency-keyed fields.
    legacy_currency = currencies[0] if len(currencies) == 1 else None
    stats = {}
    for stage in stage_keys:
        bucket = (pipeline_by_currency[legacy_currency][stage]
                  if legacy_currency else None)
        stats[stage] = {
            "count": sum(pipeline_by_currency[currency][stage]["count"]
                         for currency in currencies),
            "amount_cents": bucket["amount_cents"] if bucket else 0,
            "weighted_amount_cents": (bucket["weighted_amount_cents"]
                                       if bucket else 0),
            "currency": legacy_currency,
        }
    forecast = {}
    for category in forecast_categories:
        bucket = (forecast_by_currency[legacy_currency][category]
                  if legacy_currency else None)
        forecast[category] = {
            "count": sum(forecast_by_currency[currency][category]["count"]
                         for currency in currencies),
            "amount_cents": bucket["amount_cents"] if bucket else 0,
            "weighted_amount_cents": (bucket["weighted_amount_cents"]
                                       if bucket else 0),
            "currency": legacy_currency,
        }
    won_pairs = [(stage.pipeline_id, stage.key) for stage in definition_rows
                 if stage.closed_state == "won"]
    lost_pairs = [(stage.pipeline_id, stage.key) for stage in definition_rows
                  if stage.closed_state == "lost"]
    won_filter = (or_(*(and_(CrmDeal.pipeline_id == pair_pipeline,
                             CrmDeal.stage == pair_stage)
                        for pair_pipeline, pair_stage in won_pairs))
                  if won_pairs else CrmDeal.stage == "closed_won")
    lost_filter = (or_(*(and_(CrmDeal.pipeline_id == pair_pipeline,
                              CrmDeal.stage == pair_stage)
                         for pair_pipeline, pair_stage in lost_pairs))
                   if lost_pairs else CrmDeal.stage == "closed_lost")
    total, won, lost = (await db.execute(select(func.count(),
                                                 func.count().filter(won_filter),
                                                 func.count().filter(lost_filter))
                                          .where(*filters))).one()
    selected_pipeline = pipeline_id or next((row.id for row in pipeline_rows if row.is_default),
                                            pipeline_rows[0].id if pipeline_rows else "")
    selected_stages = [stage.key for stage in definition_rows
                       if stage.pipeline_id == selected_pipeline]
    return {"pipeline_id": selected_pipeline, "stages": selected_stages or stage_keys,
            "pipelines": [pipeline_by_pipeline[row.id]["pipeline"]
                          for row in pipeline_rows if row.id in pipeline_by_pipeline],
            "pipeline_by_pipeline": pipeline_by_pipeline,
            "pipeline": stats, "forecast": forecast,
            "currencies": currencies, "pipeline_by_currency": pipeline_by_currency,
            "forecast_by_currency": forecast_by_currency,
            "metrics": {"total_deals": total, "won_deals": won, "lost_deals": lost,
                        "win_rate": round(won / (won + lost), 4) if won + lost else 0}}


@router.get("/crm/deals/{deal_id}/history")
async def crm_deal_history(deal_id: str, auth: AuthContext = Depends(_erp_operator), db=Depends(get_db_erp)):
    d = await db.scalar(select(CrmDeal).where(CrmDeal.id == deal_id, CrmDeal.tenant_id == auth.tenant_id))
    if not d: raise HTTPException(404, "deal not found")
    rows = (await db.scalars(select(CrmDealStageHistory).where(CrmDealStageHistory.deal_id == deal_id, CrmDealStageHistory.tenant_id == auth.tenant_id).order_by(CrmDealStageHistory.created_at))).all()
    return {"history": [{"id": h.id, "pipeline_id": h.pipeline_id,
                          "from_pipeline_id": h.from_pipeline_id,
                          "to_pipeline_id": h.to_pipeline_id,
                          "from_stage": h.from_stage, "to_stage": h.to_stage,
                          "changed_by": h.changed_by,
                          "created_at": h.created_at.isoformat()} for h in rows]}


@router.post("/crm/sync-orders")
async def crm_sync_orders(auth: AuthContext = Depends(_erp_operator),
                          db=Depends(get_db_erp)):
    """Idempotently refresh the operational CRM projection from Order RPCs."""
    from MAPstore.services.shop_erp.customer_sync import sync_storefront_customers
    return {"ok": True, **await sync_storefront_customers(db, auth.tenant_id)}


def _contact_public(c: CrmContact) -> dict:
    return {
        "id": c.id, "name": c.name, "company": c.company, "email": c.email,
        "phone": c.phone, "account_id": c.account_id, "lead_source": c.lead_source,
        "owner_id": c.owner_id, "lifecycle_stage": c.lifecycle_stage,
        "custom_fields": c.custom_fields or {},
        "country": c.country, "language": c.language,
        "timezone": c.timezone, "currency": c.currency, "tags": c.tags or [],
        "segment": c.segment, "lifetime_value_cents": c.lifetime_value_cents,
        "order_count": c.order_count,
        "last_order_at": c.last_order_at.isoformat() if c.last_order_at else None,
        "health_score": c.health_score, "ai_summary": c.ai_summary,
        "status": c.status, "note": c.note,
        "archived_at": c.archived_at.isoformat() if c.archived_at else None,
        "merged_into_id": c.merged_into_id,
        "merged_at": c.merged_at.isoformat() if c.merged_at else None,
        "created_at": c.created_at.isoformat(),
        "updated_at": c.updated_at.isoformat(),
    }


def _interaction_public(i: CrmInteraction) -> dict:
    return {
        "id": i.id, "contact_id": i.contact_id, "channel": i.channel,
        "direction": i.direction, "summary": i.summary,
        "sentiment": i.sentiment, "agent_drafted": i.agent_drafted,
        "occurred_at": i.occurred_at.isoformat(), "source": i.source,
        "external_id": i.external_id, "voided_at": i.voided_at.isoformat() if i.voided_at else None,
        "correction_of_id": i.correction_of_id,
        "created_at": i.created_at.isoformat(),
    }


def _task_public(t: CrmTask) -> dict:
    return {
        "id": t.id, "contact_id": t.contact_id, "task_type": t.task_type,
        "priority": t.priority,
        "due_at": t.due_at.isoformat() if t.due_at else None,
        "done": t.done, "note": t.note,
        "archived_at": t.archived_at.isoformat() if t.archived_at else None,
        "created_at": t.created_at.isoformat(),
    }


def _parse_crm_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    # Date-only input is useful in the operations UI and means the start of
    # that day in the tenant's (currently naive UTC) CRM timestamp convention.
    try:
        return datetime.fromisoformat(value if "T" in value else value + "T00:00:00")
    except ValueError as exc:
        raise HTTPException(422, "due_at must be an ISO datetime") from exc


def _crm_interaction_datetime_key(value) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        try:
            value = _parse_crm_datetime(value)
        except HTTPException:
            return value.strip()
    if isinstance(value, datetime):
        if value.tzinfo is not None and value.utcoffset() is not None:
            value = value.astimezone(timezone.utc).replace(tzinfo=None)
        return value.isoformat(timespec="microseconds")
    return str(value).strip()


def _crm_interaction_text_key(value) -> str:
    return str(value or "").strip()


def _crm_interaction_enum_key(value) -> str:
    return _crm_interaction_text_key(value).casefold()


def _crm_interaction_matches(existing: CrmInteraction, *, contact_id: str,
                             channel: str, direction: str, summary: str,
                             occurred_at, source: str,
                             correction_of_id: str | None) -> bool:
    return (
        _crm_interaction_text_key(existing.contact_id)
        == _crm_interaction_text_key(contact_id)
        and _crm_interaction_enum_key(existing.channel)
        == _crm_interaction_enum_key(channel)
        and _crm_interaction_enum_key(existing.direction)
        == _crm_interaction_enum_key(direction)
        and _crm_interaction_text_key(existing.summary)
        == _crm_interaction_text_key(summary)
        and _crm_interaction_datetime_key(existing.occurred_at)
        == _crm_interaction_datetime_key(occurred_at)
        and _crm_interaction_enum_key(existing.source)
        == _crm_interaction_enum_key(source)
        and _crm_interaction_text_key(existing.correction_of_id)
        == _crm_interaction_text_key(correction_of_id)
    )


def _crm_csv_safe(value) -> str:
    """Prevent spreadsheet formula execution when opening exported CSVs."""
    text = "" if value is None else str(value)
    if text.startswith(("=", "+", "-", "@")):
        return "'" + text
    return text


def _crm_csv_unescape(value: str) -> str:
    """Undo our export guard for a safe import/export round trip."""
    if value.startswith("'") and len(value) > 1 and value[1] in "=+-@":
        return value[1:]
    return value


def _crm_contacts_stmt(tenant_id: str, *, search: str = "", tag: str = "",
                       status: str = "", segment: str = "",
                       include_archived: bool = False):
    stmt = select(CrmContact).where(CrmContact.tenant_id == tenant_id)
    if not include_archived:
        stmt = stmt.where(CrmContact.archived_at.is_(None))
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
    return stmt


CRM_CONTACT_SORT_FIELDS = {
    "name": CrmContact.name, "company": CrmContact.company,
    "email": CrmContact.email, "phone": CrmContact.phone,
    "country": CrmContact.country, "status": CrmContact.status,
    "lifecycle_stage": CrmContact.lifecycle_stage, "owner_id": CrmContact.owner_id,
    "segment": CrmContact.segment, "health_score": CrmContact.health_score,
    "lifetime_value_cents": CrmContact.lifetime_value_cents,
    "order_count": CrmContact.order_count, "last_order_at": CrmContact.last_order_at,
    "created_at": CrmContact.created_at, "updated_at": CrmContact.updated_at,
}


def _crm_property_public(row: CrmPropertyDefinition) -> dict:
    return {"id": row.id, "key": row.key, "name": row.name,
            "type": row.type, "options": list(row.options or []),
            "required": row.required, "status": row.status, "sort": row.sort,
            "created_at": row.created_at.isoformat(),
            "updated_at": row.updated_at.isoformat()}


def _crm_saved_view_public(row: CrmSavedView) -> dict:
    return {"id": row.id, "name": row.name, "filters": row.filters or {},
            "columns": row.columns or [], "sort": row.sort or [],
            "status": row.status, "created_at": row.created_at.isoformat(),
            "updated_at": row.updated_at.isoformat()}


async def _crm_active_properties(db, tenant_id: str) -> dict[str, CrmPropertyDefinition]:
    rows = (await db.scalars(select(CrmPropertyDefinition).where(
        CrmPropertyDefinition.tenant_id == tenant_id,
        CrmPropertyDefinition.status == "active").order_by(
            CrmPropertyDefinition.sort, CrmPropertyDefinition.created_at))).all()
    return {row.key: row for row in rows}


def _custom_value_error(definition: CrmPropertyDefinition, value) -> str | None:
    kind = definition.type
    if kind == "text":
        if not isinstance(value, str):
            return "must be text"
        if len(value) > 10000:
            return "text exceeds 10000 characters"
    elif kind == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)) \
                or not math.isfinite(float(value)):
            return "must be a finite number"
    elif kind == "date":
        if not isinstance(value, str):
            return "must be an ISO date"
        try:
            datetime.fromisoformat(value)
        except ValueError:
            return "must be an ISO date"
    elif kind == "boolean":
        if not isinstance(value, bool):
            return "must be boolean"
    elif kind == "select":
        if not isinstance(value, str) or value not in (definition.options or []):
            return "must be one of the defined options"
    return None


async def _validate_custom_fields(db, tenant_id: str, incoming: dict,
                                  existing: dict | None = None) -> dict:
    if not isinstance(incoming, dict):
        raise HTTPException(422, "custom_fields must be an object")
    properties = await _crm_active_properties(db, tenant_id)
    unknown = sorted(set(incoming) - set(properties))
    if unknown:
        raise HTTPException(422, f"unknown custom fields: {', '.join(unknown)}")
    merged = dict(existing or {})
    merged.update(incoming)
    for key, definition in properties.items():
        if definition.required and (key not in merged or merged[key] is None
                                    or merged[key] == ""):
            raise HTTPException(422, f"custom field {key} is required")
        if key in merged and merged[key] is not None:
            error = _custom_value_error(definition, merged[key])
            if error:
                raise HTTPException(422, f"custom field {key} {error}")
    return merged


async def _validate_custom_filter(db, tenant_id: str, value) -> dict:
    if not isinstance(value, dict) or len(value) > 20:
        raise HTTPException(422, "custom_fields filter must be an object with at most 20 keys")
    properties = await _crm_active_properties(db, tenant_id)
    normalized = {}
    for key, condition in value.items():
        if key not in properties:
            raise HTTPException(422, f"unknown custom field filter: {key}")
        if isinstance(condition, dict):
            if set(condition) - {"op", "value"} or "op" not in condition:
                raise HTTPException(422, "custom field filter supports only op and value")
            op_name = condition["op"]
            operand = condition.get("value")
        else:
            op_name, operand = "eq", condition
        if op_name not in {"eq", "neq", "contains", "in", "gt", "gte", "lt", "lte"}:
            raise HTTPException(422, "unsupported custom field filter operator")
        if op_name == "in":
            if not isinstance(operand, list) or len(operand) > 50:
                raise HTTPException(422, "in filter requires at most 50 values")
            values = operand
        else:
            values = [operand]
        for item in values:
            error = _custom_value_error(properties[key], item)
            if error:
                raise HTTPException(422, f"custom field filter {key} {error}")
        if op_name == "contains" and properties[key].type != "text":
            raise HTTPException(422, "contains is only supported for text fields")
        normalized[key] = {"op": op_name, "value": operand}
    return normalized


def _crm_custom_accessor(definition: CrmPropertyDefinition, key: str):
    """Build a typed JSON accessor without interpolating SQL text."""
    try:
        item = CrmContact.custom_fields[key]
        if definition.type == "number":
            return item.as_float()
        if definition.type == "boolean":
            return item.as_boolean()
        # Dates stay ISO strings so lexical ordering matches chronological order.
        return item.as_string()
    except (AttributeError, NotImplementedError) as exc:
        raise HTTPException(422, "custom field operation is not supported by this database") from exc


async def _crm_custom_filter_expressions(db, tenant_id: str, filters: dict):
    properties = await _crm_active_properties(db, tenant_id)
    expressions = []
    for key, condition in filters.items():
        definition = properties.get(key)
        if definition is None:
            raise HTTPException(422, f"unknown custom field filter: {key}")
        expr = _crm_custom_accessor(definition, key)
        op_name = condition["op"]
        operand = condition["value"]
        try:
            if op_name == "eq":
                expressions.append(expr == operand)
            elif op_name == "neq":
                expressions.append(expr.is_not(None).self_group() & (expr != operand))
            elif op_name == "contains":
                expressions.append(expr.contains(operand, autoescape=True))
            elif op_name == "in":
                expressions.append(expr.in_(operand))
            elif op_name == "gt":
                expressions.append(expr > operand)
            elif op_name == "gte":
                expressions.append(expr >= operand)
            elif op_name == "lt":
                expressions.append(expr < operand)
            elif op_name == "lte":
                expressions.append(expr <= operand)
            else:
                raise HTTPException(422, "unsupported custom field filter operator")
        except (AttributeError, NotImplementedError, TypeError, ValueError) as exc:
            raise HTTPException(422, "custom field operation is not supported by this database") from exc
    return expressions, properties


def _custom_filter_matches(fields: dict, filters: dict) -> bool:
    for key, condition in filters.items():
        if key not in fields:
            return False
        actual = fields[key]
        op_name, operand = condition["op"], condition["value"]
        if op_name == "eq" and actual != operand:
            return False
        if op_name == "neq" and actual == operand:
            return False
        if op_name == "contains" and operand not in actual:
            return False
        if op_name == "in" and actual not in operand:
            return False
        if op_name in {"gt", "gte", "lt", "lte"}:
            if op_name == "gt" and not actual > operand:
                return False
            if op_name == "gte" and not actual >= operand:
                return False
            if op_name == "lt" and not actual < operand:
                return False
            if op_name == "lte" and not actual <= operand:
                return False
    return True


async def _validate_saved_view_filters(db, tenant_id: str, filters: dict) -> dict:
    if not isinstance(filters, dict) or len(filters) > 20:
        raise HTTPException(422, "filters must be an object with at most 20 keys")
    allowed = {"search", "tag", "status", "segment", "custom_fields"}
    unknown = set(filters) - allowed
    if unknown:
        raise HTTPException(422, f"unsupported view filters: {', '.join(sorted(unknown))}")
    normalized = dict(filters)
    if "custom_fields" in normalized:
        normalized["custom_fields"] = await _validate_custom_filter(
            db, tenant_id, normalized["custom_fields"])
    return normalized


async def _crm_property_references(db, tenant_id: str, key: str) -> list[CrmContact]:
    contacts = (await db.scalars(select(CrmContact).where(
        CrmContact.tenant_id == tenant_id))).all()
    return [contact for contact in contacts
            if key in (contact.custom_fields or {})]


CRM_CONTACT_VIEW_COLUMNS = {
    "name", "company", "email", "phone", "country", "status",
    "lifecycle_stage", "owner_id", "tags", "segment", "health_score",
    "lifetime_value_cents", "order_count", "last_order_at",
}


async def _validate_saved_view_layout(db, tenant_id: str, columns: list[str],
                                     sort: list[dict]) -> tuple[list[str], list[dict]]:
    properties = await _crm_active_properties(db, tenant_id)
    allowed_columns = CRM_CONTACT_VIEW_COLUMNS | set(properties)
    normalized_columns = list(dict.fromkeys(columns))
    if any(column not in allowed_columns for column in normalized_columns):
        raise HTTPException(422, "saved view contains an unsupported column")
    normalized_sort = []
    for item in sort:
        if not isinstance(item, dict) or set(item) != {"field", "direction"}:
            raise HTTPException(422, "sort entries must contain only field and direction")
        if item["field"] not in allowed_columns:
            raise HTTPException(422, "saved view contains an unsupported sort field")
        if item["direction"] not in {"asc", "desc"}:
            raise HTTPException(422, "sort direction must be asc or desc")
        normalized_sort.append({"field": item["field"],
                                "direction": item["direction"]})
    return normalized_columns, normalized_sort


async def _crm_view_references_property(db, tenant_id: str, key: str) -> bool:
    views = (await db.scalars(select(CrmSavedView).where(
        CrmSavedView.tenant_id == tenant_id))).all()
    for view in views:
        filters = view.filters or {}
        custom = filters.get("custom_fields", {}) if isinstance(filters, dict) else {}
        if isinstance(custom, dict) and key in custom:
            return True
        if key in (view.columns or []):
            return True
        if any(isinstance(item, dict) and item.get("field") == key
               for item in (view.sort or [])):
            return True
    return False


@router.get("/crm/properties")
async def crm_list_properties(
    status: str = Query("active", pattern="^(active|archived|all)$"),
    auth: AuthContext = Depends(_erp_operator), db=Depends(get_db_erp)):
    stmt = select(CrmPropertyDefinition).where(
        CrmPropertyDefinition.tenant_id == auth.tenant_id)
    if status != "all":
        stmt = stmt.where(CrmPropertyDefinition.status == status)
    rows = (await db.scalars(stmt.order_by(
        CrmPropertyDefinition.sort, CrmPropertyDefinition.created_at))).all()
    return {"properties": [_crm_property_public(row) for row in rows]}


@router.post("/crm/properties")
async def crm_create_property(body: CrmPropertyDefinitionIn,
                              auth: AuthContext = Depends(_erp_admin),
                              db=Depends(get_db_erp)):
    exists = await db.scalar(select(CrmPropertyDefinition.id).where(
        CrmPropertyDefinition.tenant_id == auth.tenant_id,
        CrmPropertyDefinition.key == body.key))
    if exists:
        raise HTTPException(409, "property key already exists")
    row = CrmPropertyDefinition(tenant_id=auth.tenant_id,
                                **body.model_dump())
    db.add(row)
    await db.flush()
    record_audit(db, auth, action="crm.property.create",
                 entity_type="crm_property", entity_id=row.id,
                 after={"key": row.key, "type": row.type})
    await db.commit()
    await db.refresh(row)
    return {"ok": True, "property": _crm_property_public(row)}


@router.put("/crm/properties/{property_id}")
async def crm_update_property(property_id: str, body: CrmPropertyDefinitionIn,
                              auth: AuthContext = Depends(_erp_admin),
                              db=Depends(get_db_erp)):
    row = await db.scalar(select(CrmPropertyDefinition).where(
        CrmPropertyDefinition.id == property_id,
        CrmPropertyDefinition.tenant_id == auth.tenant_id))
    if not row:
        raise HTTPException(404, "property not found")
    duplicate = await db.scalar(select(CrmPropertyDefinition.id).where(
        CrmPropertyDefinition.tenant_id == auth.tenant_id,
        CrmPropertyDefinition.key == body.key,
        CrmPropertyDefinition.id != property_id))
    if duplicate:
        raise HTTPException(409, "property key already exists")
    references = await _crm_property_references(db, auth.tenant_id, row.key)
    view_reference = await _crm_view_references_property(
        db, auth.tenant_id, row.key)
    values = body.model_dump()
    if (references or view_reference) and any(values[field] != getattr(row, field)
                          for field in ("key", "type", "options", "required")):
        raise HTTPException(409, "property is referenced by contacts or views; archive it or edit only name/sort/status")
    for field, value in values.items():
        setattr(row, field, value)
    row.updated_at = _now()
    record_audit(db, auth, action="crm.property.update",
                 entity_type="crm_property", entity_id=row.id,
                 after={"key": row.key, "type": row.type, "status": row.status})
    await db.commit()
    await db.refresh(row)
    return {"ok": True, "property": _crm_property_public(row)}


@router.delete("/crm/properties/{property_id}")
async def crm_delete_property(property_id: str,
                              auth: AuthContext = Depends(_erp_admin),
                              db=Depends(get_db_erp)):
    row = await db.scalar(select(CrmPropertyDefinition).where(
        CrmPropertyDefinition.id == property_id,
        CrmPropertyDefinition.tenant_id == auth.tenant_id))
    if not row:
        raise HTTPException(404, "property not found")
    if (await _crm_property_references(db, auth.tenant_id, row.key)
            or await _crm_view_references_property(db, auth.tenant_id, row.key)):
        raise HTTPException(409, "property is referenced by contacts or views; archive it instead")
    await db.delete(row)
    record_audit(db, auth, action="crm.property.delete",
                 entity_type="crm_property", entity_id=property_id,
                 after={"key": row.key})
    await db.commit()
    return {"ok": True, "deleted": property_id}


@router.get("/crm/views")
async def crm_list_saved_views(
    status: str = Query("active", pattern="^(active|archived|all)$"),
    auth: AuthContext = Depends(_erp_operator), db=Depends(get_db_erp)):
    stmt = select(CrmSavedView).where(CrmSavedView.tenant_id == auth.tenant_id)
    if status != "all":
        stmt = stmt.where(CrmSavedView.status == status)
    rows = (await db.scalars(stmt.order_by(CrmSavedView.name))).all()
    return {"views": [_crm_saved_view_public(row) for row in rows]}


@router.post("/crm/views")
async def crm_create_saved_view(body: CrmSavedViewIn,
                                auth: AuthContext = Depends(_erp_admin),
                                db=Depends(get_db_erp)):
    filters = await _validate_saved_view_filters(db, auth.tenant_id,
                                                 body.filters)
    columns, sort = await _validate_saved_view_layout(
        db, auth.tenant_id, body.columns, body.sort)
    exists = await db.scalar(select(CrmSavedView.id).where(
        CrmSavedView.tenant_id == auth.tenant_id,
        CrmSavedView.name == body.name))
    if exists:
        raise HTTPException(409, "view name already exists")
    row = CrmSavedView(tenant_id=auth.tenant_id,
                       **{**body.model_dump(), "filters": filters,
                          "columns": columns, "sort": sort})
    db.add(row)
    await db.flush()
    record_audit(db, auth, action="crm.view.create",
                 entity_type="crm_saved_view", entity_id=row.id,
                 after={"name": row.name})
    await db.commit()
    await db.refresh(row)
    return {"ok": True, "view": _crm_saved_view_public(row)}


@router.put("/crm/views/{view_id}")
async def crm_update_saved_view(view_id: str, body: CrmSavedViewIn,
                                auth: AuthContext = Depends(_erp_admin),
                                db=Depends(get_db_erp)):
    row = await db.scalar(select(CrmSavedView).where(
        CrmSavedView.id == view_id, CrmSavedView.tenant_id == auth.tenant_id))
    if not row:
        raise HTTPException(404, "view not found")
    duplicate = await db.scalar(select(CrmSavedView.id).where(
        CrmSavedView.tenant_id == auth.tenant_id,
        CrmSavedView.name == body.name, CrmSavedView.id != view_id))
    if duplicate:
        raise HTTPException(409, "view name already exists")
    filters = await _validate_saved_view_filters(db, auth.tenant_id,
                                                 body.filters)
    columns, sort = await _validate_saved_view_layout(
        db, auth.tenant_id, body.columns, body.sort)
    for field, value in body.model_dump().items():
        if field == "filters":
            value = filters
        elif field == "columns":
            value = columns
        elif field == "sort":
            value = sort
        setattr(row, field, value)
    row.updated_at = _now()
    record_audit(db, auth, action="crm.view.update",
                 entity_type="crm_saved_view", entity_id=row.id,
                 after={"name": row.name})
    await db.commit()
    await db.refresh(row)
    return {"ok": True, "view": _crm_saved_view_public(row)}


@router.delete("/crm/views/{view_id}")
async def crm_delete_saved_view(view_id: str,
                                auth: AuthContext = Depends(_erp_admin),
                                db=Depends(get_db_erp)):
    row = await db.scalar(select(CrmSavedView).where(
        CrmSavedView.id == view_id, CrmSavedView.tenant_id == auth.tenant_id))
    if not row:
        raise HTTPException(404, "view not found")
    await db.delete(row)
    record_audit(db, auth, action="crm.view.delete",
                 entity_type="crm_saved_view", entity_id=view_id,
                 after={"name": row.name})
    await db.commit()
    return {"ok": True, "deleted": view_id}


@router.get("/crm/contacts")
async def crm_list_contacts(
    search: str = "", tag: str = "", status: str = "", segment: str = "",
    custom_fields: str = Query(""),
    include_archived: bool = False,
    sort_field: str = Query("updated_at"),
    sort_direction: str = Query("desc"),
    page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200),
    auth: AuthContext = Depends(_erp_operator), db=Depends(get_db_erp)):
    """联系人列表（搜索 / 标签 / 状态 / 分群过滤）。"""
    stmt = _crm_contacts_stmt(auth.tenant_id, search=search, tag=tag,
                              status=status, segment=segment,
                              include_archived=include_archived)
    if sort_direction not in {"asc", "desc"}:
        raise HTTPException(422, "sort_direction must be asc or desc")
    custom_filter = {}
    if custom_fields:
        try:
            custom_filter = json.loads(custom_fields)
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise HTTPException(422, "custom_fields filter must be valid JSON") from exc
        custom_filter = await _validate_custom_filter(db, auth.tenant_id,
                                                      custom_filter)
    try:
        filter_expressions, properties = await _crm_custom_filter_expressions(
            db, auth.tenant_id, custom_filter)
        stmt = stmt.where(*filter_expressions)
        if sort_field in CRM_CONTACT_SORT_FIELDS:
            sort_expr = CRM_CONTACT_SORT_FIELDS[sort_field]
        else:
            definition = properties.get(sort_field)
            if definition is None:
                raise HTTPException(422, "unsupported contact sort field")
            sort_expr = _crm_custom_accessor(definition, sort_field)
        ordering = (sort_expr.desc().nullslast() if sort_direction == "desc"
                    else sort_expr.asc().nullslast())
        total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
        rows = (await db.scalars(stmt.order_by(ordering, CrmContact.id.asc())
                                 .offset((page - 1) * page_size).limit(page_size))).all()
    except HTTPException:
        raise
    except (SQLAlchemyError, TypeError, ValueError) as exc:
        raise HTTPException(422, "custom field filter or sort is not supported by this database") from exc
    return {"total": int(total or 0), "page": page, "page_size": page_size,
            "contacts": [_contact_public(c) for c in rows]}


@router.get("/crm/contacts/export")
async def crm_export_contacts(
    search: str = "", tag: str = "", status: str = "", segment: str = "",
    custom_fields: str = Query(""),
    include_archived: bool = False,
    auth: AuthContext = Depends(_erp_operator), db=Depends(get_db_erp)):
    """导出当前联系人筛选结果；服务端限制单次最多 10,000 行。"""
    stmt = _crm_contacts_stmt(auth.tenant_id, search=search, tag=tag,
                              status=status, segment=segment,
                              include_archived=include_archived)
    custom_filter = {}
    if custom_fields:
        try:
            custom_filter = await _validate_custom_filter(
                db, auth.tenant_id, json.loads(custom_fields))
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise HTTPException(422, "custom_fields filter must be valid JSON") from exc
    try:
        filter_expressions, _ = await _crm_custom_filter_expressions(
            db, auth.tenant_id, custom_filter)
        stmt = stmt.where(*filter_expressions)
        rows = (await db.scalars(stmt.order_by(
            CrmContact.updated_at.desc(), CrmContact.id.asc()).limit(10_000))).all()
    except HTTPException:
        raise
    except (SQLAlchemyError, TypeError, ValueError) as exc:
        raise HTTPException(422, "custom field filter is not supported by this database") from exc
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["id", "name", "company", "email", "phone", "country",
                     "status", "lifecycle_stage", "owner_id", "tags",
                     "custom_fields", "segment", "order_count", "lifetime_value_cents",
                     "last_order_at", "created_at", "updated_at"])
    for c in rows:
        writer.writerow([_crm_csv_safe(value) for value in (
            c.id, c.name, c.company, c.email, c.phone, c.country, c.status,
            c.lifecycle_stage, c.owner_id,
            json.dumps(c.tags or [], ensure_ascii=False),
            json.dumps(c.custom_fields or {}, ensure_ascii=False, separators=(",", ":")),
            c.segment,
            c.order_count, c.lifetime_value_cents,
            c.last_order_at.isoformat() if c.last_order_at else "",
            c.created_at.isoformat(), c.updated_at.isoformat())])
    content = "\ufeff" + output.getvalue()
    return Response(content=content, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition":
                             'attachment; filename="crm_contacts.csv"'})


@router.post("/crm/contacts/import")
async def crm_import_contacts(file: UploadFile,
                               dry_run: bool = Query(True),
                               auth: AuthContext = Depends(_erp_admin),
                               db=Depends(get_db_erp)):
    """Validate or idempotently upsert CRM contacts from a UTF-8 CSV.

    Preview and apply intentionally accept the same file, so an apply always
    revalidates the exact bytes the operator reviewed.  Existing contacts are
    matched only inside the authenticated tenant by normalized email.
    """
    raw = await file.read(_CRM_IMPORT_MAX_BYTES + 1)
    if len(raw) > _CRM_IMPORT_MAX_BYTES:
        raise HTTPException(413, "CSV file exceeds 5 MiB limit")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise HTTPException(422, "CSV must be UTF-8") from exc
    reader = csv.DictReader(io.StringIO(text, newline=""), strict=True)
    raw_headers = reader.fieldnames or []
    if any(not isinstance(header, str) for header in raw_headers):
        raise HTTPException(422, "CSV header is required")
    headers = [header.strip().lower() for header in raw_headers]
    if not headers or any(not header for header in headers):
        raise HTTPException(422, "CSV header is required")
    if len(set(headers)) != len(headers):
        raise HTTPException(422, "CSV contains duplicate headers")
    unsupported = sorted(set(headers) - _CRM_IMPORT_COLUMNS)
    if unsupported:
        raise HTTPException(422, f"unsupported CSV columns: {', '.join(unsupported)}")

    field_max = {
        "name": 128, "company": 160, "email": 255, "phone": 64,
        "country": 64, "language": 16, "timezone": 48, "currency": 8,
        "segment": 48, "status": 24, "account_id": 36,
        "lead_source": 48, "owner_id": 36, "lifecycle_stage": 32,
    }
    errors: list[dict] = []
    error_count = 0
    candidates: list[tuple[int, CrmContactIn]] = []
    seen_emails: set[str] = set()

    def add_error(row_number: int, messages: list[str] | str):
        nonlocal error_count
        error_count += 1
        if len(errors) < _CRM_IMPORT_ERROR_LIMIT:
            errors.append({"row": row_number,
                           "errors": [messages] if isinstance(messages, str)
                           else messages})

    try:
        for row_number, source in enumerate(reader, start=2):
            if row_number - 1 > _CRM_IMPORT_MAX_ROWS:
                raise HTTPException(422, "CSV exceeds 5,000 data rows")
            # DictReader keeps original header spelling; map it to the stable
            # lower-case import contract and ignore no declared fields.
            row = {headers[index]: _crm_csv_unescape(
                       (source.get(raw_headers[index]) or "").strip())
                   for index in range(len(headers))}
            row_errors: list[str] = []
            if not row.get("email"):
                row_errors.append("email is required")
            for field, max_len in field_max.items():
                if len(row.get(field, "")) > max_len:
                    row_errors.append(f"{field} exceeds {max_len} characters")
            if "tags" in row and row.get("tags", ""):
                tags_value = row["tags"]
                if tags_value.startswith("["):
                    try:
                        parsed_tags = json.loads(tags_value)
                        if not isinstance(parsed_tags, list) or any(
                                not isinstance(tag, str) for tag in parsed_tags):
                            raise ValueError
                        row["tags"] = [tag.strip() for tag in parsed_tags
                                        if tag.strip()]
                    except (TypeError, ValueError, json.JSONDecodeError):
                        row_errors.append("tags must be a comma-separated list or JSON string array")
                else:
                    row["tags"] = [tag.strip() for tag in
                                    re.split(r"[,，]", tags_value) if tag.strip()]
                if len(row.get("tags", [])) > 50:
                    row_errors.append("tags cannot contain more than 50 items")
            elif "tags" in row:
                row["tags"] = []
            if "custom_fields" in row and row.get("custom_fields", ""):
                try:
                    parsed_fields = json.loads(row["custom_fields"])
                    if not isinstance(parsed_fields, dict):
                        raise ValueError
                    row["custom_fields"] = parsed_fields
                except (TypeError, ValueError, json.JSONDecodeError):
                    row_errors.append("custom_fields must be a JSON object")
            elif "custom_fields" in row:
                row["custom_fields"] = {}
            if row_errors:
                add_error(row_number, row_errors)
                continue
            try:
                model = CrmContactIn.model_validate(row)
            except ValidationError as exc:
                add_error(row_number, [str(item.get("msg", "invalid value"))
                                       for item in exc.errors()])
                continue
            email = model.email
            if email in seen_emails:
                add_error(row_number, "duplicate email in CSV")
                continue
            seen_emails.add(email)
            candidates.append((row_number, model))
    except csv.Error as exc:
        raise HTTPException(422, f"invalid CSV: {exc}") from exc

    # Resolve tenant-owned accounts and existing contacts in two bounded
    # queries instead of issuing up to two database round trips per CSV row.
    requested_accounts = {model.account_id for _, model in candidates
                          if model.account_id}
    owned_accounts: set[str] = set()
    requested_account_list = list(requested_accounts)
    for offset in range(0, len(requested_account_list), 500):
        owned_accounts.update((await db.scalars(select(CrmAccount.id).where(
            CrmAccount.tenant_id == auth.tenant_id,
            CrmAccount.id.in_(requested_account_list[offset:offset + 500])
        ))).all())
    account_valid: list[tuple[int, CrmContactIn]] = []
    for row_number, model in candidates:
        if model.account_id and model.account_id not in owned_accounts:
            add_error(row_number, "account_id not found in tenant")
        else:
            account_valid.append((row_number, model))
    emails = [model.email for _, model in account_valid]
    existing_rows: list[CrmContact] = []
    for offset in range(0, len(emails), 500):
        existing_stmt = select(CrmContact).where(
            CrmContact.tenant_id == auth.tenant_id,
            CrmContact.merged_into_id.is_(None),
            func.lower(CrmContact.email).in_(emails[offset:offset + 500])
        )
        if not dry_run:
            existing_stmt = existing_stmt.with_for_update()
        existing_rows.extend((await db.scalars(existing_stmt)).all())
    existing_by_email = {(contact.email or "").strip().lower(): contact
                         for contact in existing_rows}
    valid: list[tuple[int, CrmContactIn, CrmContact | None]] = []
    for row_number, model in account_valid:
        existing = existing_by_email.get(model.email)
        try:
            await _validate_custom_fields(
                db, auth.tenant_id,
                model.model_dump(exclude_unset=True).get("custom_fields", {}),
                existing=existing.custom_fields if existing else None)
        except HTTPException as exc:
            add_error(row_number, str(exc.detail))
            continue
        valid.append((row_number, model, existing))

    creates = sum(1 for _, _, existing in valid if existing is None)
    updates = len(valid) - creates
    if not dry_run:
        for row_number, model, existing in valid:
            if existing is None:
                contact = CrmContact(id=str(_uuid.uuid4()),
                                     tenant_id=auth.tenant_id,
                                     **model.model_dump())
                db.add(contact)
                record_audit(db, auth, action="crm.contact.import.create",
                             entity_type="crm_contact", entity_id=contact.id,
                             after={"email": contact.email,
                                    "source_row": row_number})
            else:
                values = model.model_dump(exclude_unset=True)
                values["custom_fields"] = await _validate_custom_fields(
                    db, auth.tenant_id, values.get("custom_fields", {}),
                    existing=existing.custom_fields or {})
                for field, value in values.items():
                    setattr(existing, field, value)
                record_audit(db, auth, action="crm.contact.import.update",
                             entity_type="crm_contact", entity_id=existing.id,
                             after={"email": existing.email,
                                    "source_row": row_number})
        await db.commit()
    return {"ok": True, "dry_run": dry_run, "total_rows": len(valid) + error_count,
            "valid_rows": len(valid), "invalid_rows": error_count,
            "created": creates if not dry_run else 0,
            "updated": updates if not dry_run else 0,
            "would_create": creates, "would_update": updates,
            "errors": errors, "errors_truncated": error_count > len(errors)}


@router.patch("/crm/contacts/bulk")
async def crm_bulk_update_contacts(body: CrmContactBulkUpdate,
                                   auth: AuthContext = Depends(_erp_admin),
                                   db=Depends(get_db_erp)):
    """批量更新联系人运营字段，严格按租户和数量边界执行。"""
    rows = (await db.scalars(select(CrmContact).where(
        CrmContact.tenant_id == auth.tenant_id,
        CrmContact.id.in_(body.contact_ids)).with_for_update())).all()
    if len(rows) != len(body.contact_ids):
        raise HTTPException(404, "one or more contacts not found")
    updates = body.model_dump(exclude_unset=True,
                              exclude={"contact_ids", "tag_operation"})
    for c in rows:
        _crm_require_active(c, "contact")
        before = {field: (list(getattr(c, field) or []) if field == "tags"
                          else getattr(c, field)) for field in updates}
        for field, value in updates.items():
            if field == "tags":
                incoming = list(dict.fromkeys(value or []))
                existing = list(dict.fromkeys(c.tags or []))
                if body.tag_operation == "replace":
                    value = incoming
                elif body.tag_operation == "remove":
                    value = [tag for tag in existing if tag not in set(incoming)]
                else:  # add is intentionally the safe backward-compatible default
                    value = list(dict.fromkeys(existing + incoming))
                if len(value) > 50:
                    raise HTTPException(422, "resulting tags exceed 50 items")
            if field == "custom_fields":
                value = await _validate_custom_fields(
                    db, auth.tenant_id, value or {}, existing=c.custom_fields or {})
            setattr(c, field, value)
        c.updated_at = _now()
        record_audit(
            db, auth, action="crm.contact.bulk_update",
            entity_type="crm_contact", entity_id=c.id, before=before,
            after={field: (list(getattr(c, field) or []) if field == "tags"
                           else getattr(c, field)) for field in updates},
            metadata={"tag_operation": body.tag_operation})
    await db.commit()
    return {"ok": True, "updated": len(rows),
            "contact_ids": [c.id for c in rows]}


@router.post("/crm/contacts")
async def crm_create_contact(body: CrmContactIn,
                              auth: AuthContext = Depends(_erp_admin),
                              db=Depends(get_db_erp)):
    await _crm_account(db, auth.tenant_id, body.account_id)
    await _validate_custom_fields(db, auth.tenant_id, body.custom_fields)
    if body.email and await db.scalar(select(CrmContact.id).where(
            CrmContact.tenant_id == auth.tenant_id,
            CrmContact.merged_into_id.is_(None),
            func.lower(CrmContact.email) == body.email)):
        raise HTTPException(409, "contact email already exists")
    c = CrmContact(tenant_id=auth.tenant_id, **body.model_dump())
    db.add(c)
    await db.flush()
    record_audit(db, auth, action="crm.contact.create",
                 entity_type="crm_contact", entity_id=c.id,
                 after={"name": c.name})
    await db.commit()
    await db.refresh(c)
    return {"ok": True, "contact": _contact_public(c)}


@router.post("/crm/contacts/{contact_id}/archive")
async def crm_archive_contact(contact_id: str, auth: AuthContext = Depends(_erp_admin), db=Depends(get_db_erp)):
    c = await db.scalar(select(CrmContact).where(
        CrmContact.id == contact_id,
        CrmContact.tenant_id == auth.tenant_id).with_for_update())
    if not c: raise HTTPException(404, "contact not found")
    _crm_require_active(c, "contact")
    c.archived_at = c.archived_at or _now(); c.updated_at = _now()
    record_audit(db, auth, action="crm.contact.archive", entity_type="crm_contact", entity_id=c.id,
                 after={"archived_at": c.archived_at.isoformat()})
    await db.commit(); await db.refresh(c)
    return {"ok": True, "contact": _contact_public(c)}


@router.post("/crm/contacts/{contact_id}/restore")
async def crm_restore_contact(contact_id: str, auth: AuthContext = Depends(_erp_admin), db=Depends(get_db_erp)):
    c = await db.scalar(select(CrmContact).where(
        CrmContact.id == contact_id,
        CrmContact.tenant_id == auth.tenant_id).with_for_update())
    if not c: raise HTTPException(404, "contact not found")
    if c.merged_into_id:
        raise HTTPException(409, "merged contact cannot be restored")
    if c.account_id:
        await _crm_account(db, auth.tenant_id, c.account_id)
    c.archived_at = None; c.updated_at = _now()
    record_audit(db, auth, action="crm.contact.restore", entity_type="crm_contact", entity_id=c.id,
                 after={"archived_at": None})
    await db.commit(); await db.refresh(c)
    return {"ok": True, "contact": _contact_public(c)}


@router.post("/crm/contacts/{contact_id}/merge")
async def crm_merge_contact(contact_id: str, body: CrmContactMergeIn,
                            auth: AuthContext = Depends(_erp_admin),
                            db=Depends(get_db_erp)):
    """Merge a duplicate contact into the path contact atomically.

    The path contact is the surviving primary record.  The secondary record is
    retained as immutable lineage, while operational associations are moved to
    the primary.  Consent is deliberately resolved fail-closed: a channel is
    subscribed only when both records explicitly say subscribed.
    """
    if contact_id == body.secondary_id:
        raise HTTPException(422, "primary and secondary contacts must differ")

    # Stable lock ordering avoids two opposite-direction merge requests
    # deadlocking.  Tenant filtering also prevents contact existence leakage.
    contact_ids = sorted((contact_id, body.secondary_id))
    contacts = (await db.scalars(select(CrmContact).where(
        CrmContact.tenant_id == auth.tenant_id,
        CrmContact.id.in_(contact_ids),
    ).order_by(CrmContact.id.asc()).with_for_update())).all()
    by_id = {contact.id: contact for contact in contacts}
    primary = by_id.get(contact_id)
    secondary = by_id.get(body.secondary_id)
    if primary is None or secondary is None:
        raise HTTPException(404, "one or more contacts not found")
    _crm_require_active(primary, "primary contact")
    _crm_require_active(secondary, "secondary contact")

    async def reject_merge(reason: str, details: dict) -> None:
        """Persist a rejected merge decision before returning 409."""
        record_audit(
            db, auth, action="crm.contact.merge_rejected",
            entity_type="crm_contact", entity_id=primary.id,
            before={"primary_id": primary.id, "secondary_id": secondary.id},
            after={"status": "rejected", "reason": reason, **details})
        await db.commit()
        raise HTTPException(409, reason)

    # E2 profiles are weakly linked by contact_id, while ledgers and
    # subscriptions point at profile_id.  Lock profiles after the contacts
    # (the same order used by membership_b2b writes) so a merge cannot race a
    # balance mutation.  The primary profile survives; all secondary-owned
    # append-only rows are reassigned before the duplicate profile is removed.
    tenant_id = auth.tenant_id
    profiles = (await db.scalars(select(CustomerProfile).where(
        CustomerProfile.tenant_id == tenant_id,
        CustomerProfile.contact_id.in_((primary.id, secondary.id)),
    ).order_by(CustomerProfile.id.asc()).with_for_update())).all()
    profile_by_contact = {profile.contact_id: profile for profile in profiles}
    primary_profile = profile_by_contact.get(primary.id)
    secondary_profile = profile_by_contact.get(secondary.id)
    membership_summary = {
        "primary_profile_id": primary_profile.id if primary_profile else None,
        "secondary_profile_id": secondary_profile.id
        if secondary_profile else None,
        "profiles_reassigned": 0,
        "profiles_retired": 0,
        "points_ledger_redirected": 0,
        "store_credit_ledger_redirected": 0,
        "subscriptions_redirected": 0,
        "points_balance_before": 0,
        "points_balance_after": 0,
        "store_credit_cents_before": 0,
        "store_credit_cents_after": 0,
    }

    if primary_profile is not None and secondary_profile is not None:
        if (primary_profile.user_id and secondary_profile.user_id
                and primary_profile.user_id != secondary_profile.user_id):
            await reject_merge(
                "customer profiles have conflicting user_id values",
                {"conflict": "user_id"})
        primary_preferences = dict(primary_profile.preferences or {})
        secondary_preferences = dict(secondary_profile.preferences or {})
        preference_conflicts = sorted(
            key for key in set(primary_preferences) & set(secondary_preferences)
            if primary_preferences[key] != secondary_preferences[key])
        if preference_conflicts:
            await reject_merge(
                "customer profiles have conflicting preferences",
                {"conflict": "preferences", "keys": preference_conflicts})

        tier_rank = {"bronze": 0, "silver": 1, "gold": 2, "platinum": 3}
        if (primary_profile.tier not in tier_rank
                or secondary_profile.tier not in tier_rank):
            await reject_merge(
                "customer profiles have an unknown tier",
                {"conflict": "tier"})

        # A non-empty ledger is authoritative for its profile cache.  Legacy
        # profiles with no ledger rows are treated as opening balances; they
        # are still conserved rather than silently discarded.
        for label, model, amount_field, cache_field in (
            ("points", CustomerPointsLedger, "delta", "points_balance"),
            ("store_credit", CustomerStoreCredit, "amount_cents",
             "store_credit_cents"),
        ):
            for profile in (primary_profile, secondary_profile):
                count, total = (await db.execute(select(
                    func.count(model.id),
                    func.coalesce(func.sum(getattr(model, amount_field)), 0),
                ).where(
                    model.tenant_id == tenant_id,
                    model.profile_id == profile.id,
                ))).one()
                if count and int(total or 0) != int(
                        getattr(profile, cache_field) or 0):
                    await reject_merge(
                        f"{label} profile balance is not ledger-consistent",
                        {"conflict": f"{label}_balance",
                         "profile_id": profile.id,
                         "cached": int(getattr(profile, cache_field) or 0),
                         "ledger": int(total or 0)})

        membership_summary["points_balance_before"] = (
            int(primary_profile.points_balance or 0)
            + int(secondary_profile.points_balance or 0))
        membership_summary["store_credit_cents_before"] = (
            int(primary_profile.store_credit_cents or 0)
            + int(secondary_profile.store_credit_cents or 0))
        primary_profile.points_balance = membership_summary[
            "points_balance_before"]
        primary_profile.store_credit_cents = membership_summary[
            "store_credit_cents_before"]
        primary_profile.user_id = primary_profile.user_id or secondary_profile.user_id
        primary_profile.tier = max(
            (primary_profile.tier, secondary_profile.tier),
            key=lambda value: tier_rank[value])
        primary_profile.preferences = {
            **secondary_preferences, **primary_preferences}

        points_result = await db.execute(update(CustomerPointsLedger).where(
            CustomerPointsLedger.tenant_id == tenant_id,
            CustomerPointsLedger.profile_id == secondary_profile.id,
        ).values(profile_id=primary_profile.id))
        credit_result = await db.execute(update(CustomerStoreCredit).where(
            CustomerStoreCredit.tenant_id == tenant_id,
            CustomerStoreCredit.profile_id == secondary_profile.id,
        ).values(profile_id=primary_profile.id))
        subscriptions_result = await db.execute(update(CustomerSubscription).where(
            CustomerSubscription.tenant_id == tenant_id,
            CustomerSubscription.profile_id == secondary_profile.id,
        ).values(profile_id=primary_profile.id))
        membership_summary["points_ledger_redirected"] = int(
            points_result.rowcount or 0)
        membership_summary["store_credit_ledger_redirected"] = int(
            credit_result.rowcount or 0)
        membership_summary["subscriptions_redirected"] = int(
            subscriptions_result.rowcount or 0)
        await db.delete(secondary_profile)
        membership_summary["profiles_retired"] = 1
    elif secondary_profile is not None:
        # If the primary had no profile, retain the secondary profile's
        # identity and move its weak contact reference.  This preserves every
        # balance, ledger row, preference, and subscription without creating a
        # synthetic profile.
        secondary_profile.contact_id = primary.id
        primary_profile = secondary_profile
        membership_summary["primary_profile_id"] = primary_profile.id
        membership_summary["profiles_reassigned"] = 1

    if primary_profile is not None and not membership_summary[
            "points_balance_before"]:
        membership_summary["points_balance_before"] = int(
            primary_profile.points_balance or 0)
    if primary_profile is not None and not membership_summary[
            "store_credit_cents_before"]:
        membership_summary["store_credit_cents_before"] = int(
            primary_profile.store_credit_cents or 0)

    if primary_profile is not None:
        membership_summary["points_balance_after"] = int(
            primary_profile.points_balance or 0)
        membership_summary["store_credit_cents_after"] = int(
            primary_profile.store_credit_cents or 0)
        active_subscription = await db.scalar(select(CustomerSubscription.id).where(
            CustomerSubscription.tenant_id == tenant_id,
            CustomerSubscription.profile_id == primary_profile.id,
            CustomerSubscription.status == "active",
        ).limit(1))
        primary_profile.subscribed = active_subscription is not None
        primary_profile.updated_at = _now()

    # Preserve explicit primary choices while filling only genuinely empty
    # profile fields from the duplicate.  Collection and commerce snapshots
    # use deterministic, non-additive rules so merge cannot double-count.
    fill_empty_fields = (
        "name", "company", "account_id", "email", "phone", "country",
        "language", "timezone", "currency", "segment", "status",
        "lead_source", "owner_id", "lifecycle_stage", "note", "ai_summary",
    )
    for field in fill_empty_fields:
        if not getattr(primary, field) and getattr(secondary, field):
            setattr(primary, field, getattr(secondary, field))
    merged_tags = list(dict.fromkeys(
        list(primary.tags or []) + list(secondary.tags or [])))
    if len(merged_tags) > 50:
        raise HTTPException(
            422, "merged contact tags would exceed 50; remove tags first")
    primary.tags = merged_tags
    secondary_custom_fields = dict(secondary.custom_fields or {})
    secondary_custom_fields.update(primary.custom_fields or {})
    primary.custom_fields = await _validate_custom_fields(
        db, auth.tenant_id, secondary_custom_fields)
    primary.order_count = max(int(primary.order_count or 0),
                              int(secondary.order_count or 0))
    primary.lifetime_value_cents = max(
        int(primary.lifetime_value_cents or 0),
        int(secondary.lifetime_value_cents or 0))
    primary.last_order_at = max(
        (value for value in (primary.last_order_at, secondary.last_order_at)
         if value is not None), default=None)

    merged_at = _now()
    tenant_id = auth.tenant_id
    redirected: dict[str, int] = {}

    # Completed/history rows keep their original content and idempotency keys;
    # only the operational contact reference moves to the surviving record.
    for label, model in (
        ("interactions", CrmInteraction),
        ("tasks", CrmTask),
        ("deals", CrmDeal),
        ("marketing_events", MarketingEvent),
    ):
        result = await db.execute(update(model).where(
            model.tenant_id == tenant_id,
            model.contact_id == secondary.id,
        ).values(contact_id=primary.id))
        redirected[label] = int(result.rowcount or 0)

    quote_result = await db.execute(update(B2bQuoteRequest).where(
        B2bQuoteRequest.tenant_id == tenant_id,
        B2bQuoteRequest.contact_id == secondary.id,
    ).values(contact_id=primary.id))
    redirected["b2b_quotes"] = int(quote_result.rowcount or 0)
    redirected["customer_profiles"] = int(
        membership_summary["profiles_reassigned"]
        + membership_summary["profiles_retired"])
    redirected["customer_points_ledgers"] = membership_summary[
        "points_ledger_redirected"]
    redirected["customer_store_credits"] = membership_summary[
        "store_credit_ledger_redirected"]
    redirected["customer_subscriptions"] = membership_summary[
        "subscriptions_redirected"]

    primary_health_score = int(
        primary.health_score if primary.health_score is not None else 100)
    secondary_health_score = int(
        secondary.health_score if secondary.health_score is not None else 100)
    primary.health_score = min(primary_health_score, secondary_health_score)

    # A queued plan for the duplicate must never execute after identity merge.
    # Sent/delivered history remains historical and is merely linked to the
    # primary; planned/no-send dry-run/queued/pending states are superseded.
    pending_delivery_states = ("planned", "dry_run", "queued", "pending")
    superseded_deliveries = await db.execute(update(MarketingDelivery).where(
        MarketingDelivery.tenant_id == tenant_id,
        MarketingDelivery.contact_id == secondary.id,
        MarketingDelivery.status.in_(pending_delivery_states),
    ).values(status="superseded"))
    redirected_deliveries = await db.execute(update(MarketingDelivery).where(
        MarketingDelivery.tenant_id == tenant_id,
        MarketingDelivery.contact_id == secondary.id,
    ).values(contact_id=primary.id))
    redirected["marketing_deliveries"] = int(
        redirected_deliveries.rowcount or 0)

    # Preserve intentional re-entry history owned by one contact.  A live
    # enrollment is cancelled when the merged identity already has a live
    # enrollment for the same flow, preventing double execution.
    enrollments = (await db.scalars(select(FlowEnrollment).where(
        FlowEnrollment.tenant_id == tenant_id,
        FlowEnrollment.contact_id.in_((primary.id, secondary.id)),
    ).order_by(FlowEnrollment.created_at.asc(), FlowEnrollment.id.asc())
      .with_for_update())).all()
    live_states = {"active", "paused"}
    primary_live_flows = {
        enrollment.flow_id for enrollment in enrollments
        if enrollment.contact_id == primary.id
        and enrollment.status in live_states
    }
    cancelled_enrollments = 0
    redirected_enrollments = 0
    for enrollment in enrollments:
        if enrollment.contact_id != secondary.id:
            continue
        if (enrollment.status in live_states
                and enrollment.flow_id in primary_live_flows):
            enrollment.status = "cancelled"
            enrollment.last_error = (
                f"contact merged into {primary.id}; primary already has a "
                f"live enrollment for flow {enrollment.flow_id}")
            cancelled_enrollments += 1
        elif enrollment.status in live_states:
            # The first surviving live enrollment from the secondary now owns
            # this flow slot; later live rows for the same flow are conflicts.
            primary_live_flows.add(enrollment.flow_id)
        enrollment.contact_id = primary.id
        enrollment.updated_at = merged_at
        redirected_enrollments += 1
    redirected["flow_enrollments"] = redirected_enrollments

    # Move the append-only consent history to the surviving identity, then
    # append one explicit merge decision per channel.  Missing consent on
    # either duplicate is treated as unsubscribed; unknown legacy values are
    # treated as suppressed rather than silently granting permission.
    history_result = await db.execute(update(MarketingConsentHistory).where(
        MarketingConsentHistory.tenant_id == tenant_id,
        MarketingConsentHistory.contact_id == secondary.id,
    ).values(contact_id=primary.id))
    redirected["consent_history"] = int(history_result.rowcount or 0)
    consents = (await db.scalars(select(MarketingConsent).where(
        MarketingConsent.tenant_id == tenant_id,
        MarketingConsent.contact_id.in_((primary.id, secondary.id)),
    ).order_by(MarketingConsent.channel.asc(), MarketingConsent.id.asc())
      .with_for_update())).all()
    consent_by_contact = {
        primary.id: {},
        secondary.id: {},
    }
    for consent in consents:
        consent_by_contact[consent.contact_id][consent.channel] = consent
    channels = sorted(set(consent_by_contact[primary.id])
                      | set(consent_by_contact[secondary.id]))
    consent_resolution: dict[str, str] = {}
    consent_rank = {"subscribed": 0, "unsubscribed": 1, "suppressed": 2}

    def conservative_status(value: str | None) -> str:
        return value if value in consent_rank else "suppressed"

    for channel in channels:
        primary_consent = consent_by_contact[primary.id].get(channel)
        secondary_consent = consent_by_contact[secondary.id].get(channel)
        primary_status = (conservative_status(primary_consent.status)
                          if primary_consent else "unsubscribed")
        secondary_status = (conservative_status(secondary_consent.status)
                            if secondary_consent else "unsubscribed")
        resolved_status = max(
            (primary_status, secondary_status),
            key=lambda status: consent_rank[status])
        current = primary_consent or secondary_consent
        if primary_consent is not None and secondary_consent is not None:
            await db.delete(secondary_consent)
        elif secondary_consent is not None:
            secondary_consent.contact_id = primary.id
        current.status = resolved_status
        current.source = "crm_contact_merge"
        current.changed_at = merged_at
        db.add(MarketingConsentHistory(
            tenant_id=tenant_id, contact_id=primary.id, channel=channel,
            status=resolved_status, source="crm_contact_merge",
            changed_at=merged_at))
        consent_resolution[channel] = resolved_status

    secondary.merged_into_id = primary.id
    secondary.merged_at = merged_at
    secondary.archived_at = merged_at
    secondary.updated_at = merged_at
    primary.updated_at = merged_at

    merge_summary = {
        "primary_id": primary.id,
        "secondary_id": secondary.id,
        "redirected": redirected,
        "membership": membership_summary,
        "health_score": {
            "primary_before": primary_health_score,
            "secondary_before": secondary_health_score,
            "resolved": primary.health_score,
            "rule": "minimum",
        },
        "superseded_deliveries": int(superseded_deliveries.rowcount or 0),
        "cancelled_enrollments": cancelled_enrollments,
        "consent": consent_resolution,
    }
    record_audit(
        db, auth, action="crm.contact.merge", entity_type="crm_contact",
        entity_id=primary.id,
        before={"primary_id": primary.id, "secondary_id": secondary.id},
        after=merge_summary)
    await db.commit()
    await db.refresh(primary)
    await db.refresh(secondary)
    return {
        "ok": True,
        **merge_summary,
        "primary": _contact_public(primary),
        "merged_contact": _contact_public(secondary),
    }


@router.get("/crm/contacts/{contact_id}")
async def crm_get_contact(contact_id: str,
                          auth: AuthContext = Depends(_erp_operator),
                          db=Depends(get_db_erp)):
    c = await db.scalar(select(CrmContact).where(
        CrmContact.id == contact_id,
        CrmContact.tenant_id == auth.tenant_id,
        CrmContact.archived_at.is_(None)))
    if not c:
        raise HTTPException(404, "contact not found")
    return {"contact": _contact_public(c)}


@router.put("/crm/contacts/{contact_id}")
async def crm_update_contact(contact_id: str, body: CrmContactIn,
                             auth: AuthContext = Depends(_erp_admin),
                             db=Depends(get_db_erp)):
    c = await db.scalar(select(CrmContact).where(
        CrmContact.id == contact_id,
        CrmContact.tenant_id == auth.tenant_id).with_for_update())
    if not c:
        raise HTTPException(404, "contact not found")
    _crm_require_active(c, "contact")
    await _crm_account(db, auth.tenant_id, body.account_id)
    if body.email and await db.scalar(select(CrmContact.id).where(
            CrmContact.tenant_id == auth.tenant_id,
            CrmContact.merged_into_id.is_(None),
            func.lower(CrmContact.email) == body.email,
            CrmContact.id != contact_id)):
        raise HTTPException(409, "contact email already exists")
    values = body.model_dump(exclude_unset=True)
    values["custom_fields"] = await _validate_custom_fields(
        db, auth.tenant_id, values.get("custom_fields", {}),
        existing=c.custom_fields or {})
    before = {field: _crm_audit_value(list(getattr(c, field) or []) if field == "tags"
                      else getattr(c, field)) for field in values}
    for k, v in values.items():
        setattr(c, k, v)
    c.updated_at = _now()
    record_audit(db, auth, action="crm.contact.update", entity_type="crm_contact",
                 entity_id=c.id, before=before,
                 after={field: _crm_audit_value(list(getattr(c, field) or []) if field == "tags"
                                else getattr(c, field)) for field in values})
    await db.commit()
    await db.refresh(c)
    return {"ok": True, "contact": _contact_public(c)}


@router.delete("/crm/contacts/{contact_id}")
async def crm_delete_contact(contact_id: str,
                             auth: AuthContext = Depends(_erp_admin),
                             db=Depends(get_db_erp)):
    c = await db.scalar(select(CrmContact).where(
        CrmContact.id == contact_id,
        CrmContact.tenant_id == auth.tenant_id).with_for_update())
    if not c:
        raise HTTPException(404, "contact not found")
    _crm_require_active(c, "contact")
    c.archived_at = c.archived_at or _now(); c.updated_at = _now()
    record_audit(db, auth, action="crm.contact.archive", entity_type="crm_contact", entity_id=c.id,
                 after={"archived_at": c.archived_at.isoformat(), "via": "delete"})
    await db.commit(); await db.refresh(c)
    return {"ok": True, "contact": _contact_public(c)}


@router.post("/crm/contacts/{contact_id}/enrich")
async def crm_enrich_contact(contact_id: str, body: CrmEnrichIn,
                             auth: AuthContext = Depends(_erp_operator),
                             db=Depends(get_db_erp)):
    """Agent 富集：标签 / 分群 / 健康分 / 摘要（网关不可用降级保留原值）。"""
    c = await db.scalar(select(CrmContact).where(
        CrmContact.id == contact_id,
        CrmContact.tenant_id == auth.tenant_id))
    if not c:
        raise HTTPException(404, "contact not found")
    _crm_require_active(c, "contact")
    before = {"tags": list(c.tags or []), "segment": c.segment,
              "health_score": c.health_score, "ai_summary": c.ai_summary}
    out = await erp_ai.crm_enrich_contact(
        auth.tenant_id, db, _contact_public(c), body.orders_summary)
    if out:
        c = await db.scalar(select(CrmContact).where(
            CrmContact.id == contact_id,
            CrmContact.tenant_id == auth.tenant_id).with_for_update()
            .execution_options(populate_existing=True))
        if not c:
            raise HTTPException(404, "contact not found")
        _crm_require_active(c, "contact")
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
        record_audit(db, auth, action="crm.contact.enrich", entity_type="crm_contact",
                     entity_id=c.id, before=before,
                     after={"tags": c.tags, "segment": c.segment,
                                            "health_score": c.health_score})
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
        CrmContact.id == contact_id,
        CrmContact.tenant_id == auth.tenant_id))
    if not c:
        raise HTTPException(404, "contact not found")
    _crm_require_active(c, "contact")
    lang = body.lang or c.language or "en"
    text = await erp_ai.crm_draft_followup(
        auth.tenant_id, db, _contact_public(c), body.context, lang)
    if text:
        c = await db.scalar(select(CrmContact).where(
            CrmContact.id == contact_id,
            CrmContact.tenant_id == auth.tenant_id).with_for_update()
            .execution_options(populate_existing=True))
        if not c:
            raise HTTPException(404, "contact not found")
        _crm_require_active(c, "contact")
        interaction = CrmInteraction(tenant_id=auth.tenant_id, contact_id=c.id,
                                      channel="email", direction="out",
                                      summary=text[:1000], agent_drafted=True,
                                      source="ai", occurred_at=_now())
        db.add(interaction); await db.flush()
        record_audit(db, auth, action="crm.interaction.create",
                     entity_type="crm_interaction", entity_id=interaction.id,
                     after={"contact_id": c.id, "source": "ai", "agent_drafted": True})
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
    _crm_require_active(c, "contact")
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
                                 auth: AuthContext = Depends(_erp_admin),
                                 db=Depends(get_db_erp)):
    values = body.model_dump()
    requested_occurred_at = _parse_crm_datetime(values.get("occurred_at"))
    if body.external_id:
        existing = await db.scalar(select(CrmInteraction).where(
            CrmInteraction.tenant_id == auth.tenant_id,
            CrmInteraction.external_id == body.external_id))
        if existing:
            if not _crm_interaction_matches(
                    existing, contact_id=body.contact_id,
                    channel=body.channel, direction=body.direction,
                    summary=body.summary,
                    occurred_at=requested_occurred_at or existing.occurred_at,
                    source=body.source, correction_of_id=None):
                raise HTTPException(409, "external_id is already used by a different interaction")
            return {"ok": True, "idempotent": True, "interaction": _interaction_public(existing)}
    # Idempotent replays above may read a historical interaction, but a new
    # write must never attach to an archived contact.
    await _crm_contact(db, auth.tenant_id, body.contact_id)
    occurred_at = requested_occurred_at or _now()
    values.pop("occurred_at")
    values["occurred_at"] = occurred_at
    i = CrmInteraction(tenant_id=auth.tenant_id, **values)
    db.add(i)
    try:
        await db.flush()
    except IntegrityError as exc:
        if not body.external_id:
            raise
        await db.rollback()
        winner = await db.scalar(select(CrmInteraction).where(
            CrmInteraction.tenant_id == auth.tenant_id,
            CrmInteraction.external_id == body.external_id))
        if not winner:
            raise exc
        if not _crm_interaction_matches(
                winner, contact_id=body.contact_id, channel=body.channel,
                direction=body.direction, summary=body.summary,
                occurred_at=requested_occurred_at or winner.occurred_at,
                source=body.source, correction_of_id=None):
            raise HTTPException(409, "external_id is already used by a different interaction")
        return {"ok": True, "idempotent": True, "interaction": _interaction_public(winner)}
    record_audit(db, auth, action="crm.interaction.create",
                 entity_type="crm_interaction", entity_id=i.id,
                 after={"contact_id": i.contact_id, "occurred_at": occurred_at.isoformat(),
                        "external_id": i.external_id})
    await db.commit()
    await db.refresh(i)
    return {"ok": True, "interaction": _interaction_public(i)}


@router.get("/crm/contacts/{contact_id}/timeline")
async def crm_timeline(contact_id: str,
                       page: int = Query(1, ge=1),
                       page_size: int = Query(50, ge=1, le=200),
                       include_voided: bool = True,
                       auth: AuthContext = Depends(_erp_operator),
                       db=Depends(get_db_erp)):
    c = await db.scalar(select(CrmContact).where(
        CrmContact.id == contact_id, CrmContact.tenant_id == auth.tenant_id))
    if not c:
        raise HTTPException(404, "contact not found")
    stmt = select(CrmInteraction).where(
        CrmInteraction.contact_id == contact_id,
        CrmInteraction.tenant_id == auth.tenant_id)
    if not include_voided:
        stmt = stmt.where(CrmInteraction.voided_at.is_(None))
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = (await db.scalars(stmt.order_by(
        CrmInteraction.occurred_at.desc(), CrmInteraction.created_at.desc(),
        CrmInteraction.id.desc()).offset((page - 1) * page_size).limit(page_size))).all()
    return {"total": int(total or 0), "page": page, "page_size": page_size,
            "interactions": [_interaction_public(i) for i in rows]}


@router.post("/crm/interactions/{interaction_id}/void")
async def crm_void_interaction(interaction_id: str, auth: AuthContext = Depends(_erp_admin), db=Depends(get_db_erp)):
    original = await db.scalar(select(CrmInteraction).where(
        CrmInteraction.id == interaction_id,
        CrmInteraction.tenant_id == auth.tenant_id))
    if not original: raise HTTPException(404, "interaction not found")
    if original.voided_at is None:
        original.voided_at = _now()
        record_audit(db, auth, action="crm.interaction.void",
                     entity_type="crm_interaction", entity_id=original.id,
                     before={"voided_at": None},
                     after={"voided_at": original.voided_at.isoformat()})
        await db.commit(); await db.refresh(original)
    return {"ok": True, "interaction": _interaction_public(original)}


@router.post("/crm/interactions/{interaction_id}/correction")
async def crm_correct_interaction(interaction_id: str, body: CrmInteractionCorrectionIn,
                                  auth: AuthContext = Depends(_erp_admin), db=Depends(get_db_erp)):
    original = await db.scalar(select(CrmInteraction).where(
        CrmInteraction.id == interaction_id,
        CrmInteraction.tenant_id == auth.tenant_id))
    if not original: raise HTTPException(404, "interaction not found")
    values = body.model_dump()
    requested_occurred_at = _parse_crm_datetime(values.get("occurred_at"))
    if body.external_id:
        existing = await db.scalar(select(CrmInteraction).where(
            CrmInteraction.tenant_id == auth.tenant_id,
            CrmInteraction.external_id == body.external_id))
        if existing:
            if not _crm_interaction_matches(
                    existing, contact_id=original.contact_id,
                    channel=body.channel, direction=body.direction,
                    summary=body.summary,
                    occurred_at=requested_occurred_at or existing.occurred_at,
                    source=body.source, correction_of_id=original.id):
                raise HTTPException(409, "external_id is already used by a different interaction")
            return {"ok": True, "idempotent": True, "interaction": _interaction_public(existing)}
    await _crm_contact(db, auth.tenant_id, original.contact_id)
    occurred_at = requested_occurred_at or original.occurred_at
    values.pop("occurred_at")
    values["occurred_at"] = occurred_at
    corrected = CrmInteraction(tenant_id=auth.tenant_id, contact_id=original.contact_id,
                               correction_of_id=original.id, **values)
    db.add(corrected)
    try:
        await db.flush()
    except IntegrityError as exc:
        if not body.external_id:
            raise
        await db.rollback()
        winner = await db.scalar(select(CrmInteraction).where(
            CrmInteraction.tenant_id == auth.tenant_id,
            CrmInteraction.external_id == body.external_id))
        if not winner:
            raise exc
        if not _crm_interaction_matches(
                winner, contact_id=original.contact_id, channel=body.channel,
                direction=body.direction, summary=body.summary,
                occurred_at=requested_occurred_at or winner.occurred_at,
                source=body.source, correction_of_id=original.id):
            raise HTTPException(409, "external_id is already used by a different interaction")
        return {"ok": True, "idempotent": True, "interaction": _interaction_public(winner)}
    record_audit(db, auth, action="crm.interaction.correction",
                 entity_type="crm_interaction", entity_id=corrected.id,
                 after={"correction_of_id": original.id,
                        "occurred_at": occurred_at.isoformat()})
    await db.commit(); await db.refresh(corrected)
    return {"ok": True, "interaction": _interaction_public(corrected)}


@router.get("/crm/tasks")
async def crm_list_tasks(status: str = "", priority: str = "",
                         overdue: bool = False, contact_id: str = "",
                         include_archived: bool = False,
                         page: int = Query(1, ge=1),
                         page_size: int = Query(100, ge=1, le=500),
                         auth: AuthContext = Depends(_erp_operator),
                         db=Depends(get_db_erp)):
    if status not in {"", "open", "done"}:
        raise HTTPException(422, "invalid task status")
    if priority not in {"", "high", "normal", "low"}:
        raise HTTPException(422, "invalid task priority")
    stmt = select(CrmTask).where(CrmTask.tenant_id == auth.tenant_id)
    if not include_archived:
        stmt = stmt.where(CrmTask.archived_at.is_(None))
    if status == "open":
        stmt = stmt.where(CrmTask.done.is_(False))
    elif status == "done":
        stmt = stmt.where(CrmTask.done.is_(True))
    if priority:
        stmt = stmt.where(CrmTask.priority == priority)
    if overdue:
        stmt = stmt.where(CrmTask.done.is_(False), CrmTask.due_at < _now())
    if contact_id:
        stmt = stmt.where(CrmTask.contact_id == contact_id)
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = (await db.scalars(stmt.order_by(
        CrmTask.done.asc(), CrmTask.due_at.asc().nullslast(),
        CrmTask.created_at.desc()).offset((page - 1) * page_size)
        .limit(page_size))).all()
    contact_ids = {t.contact_id for t in rows if t.contact_id}
    contacts = (await db.scalars(select(CrmContact).where(
        CrmContact.tenant_id == auth.tenant_id,
        CrmContact.id.in_(contact_ids)))).all() if contact_ids else []
    names = {c.id: {"name": c.name, "email": c.email} for c in contacts}
    return {"total": int(total or 0), "page": page, "page_size": page_size,
            "tasks": [{**_task_public(t),
                        "contact_name": names.get(t.contact_id, {}).get("name", ""),
                        "contact_email": names.get(t.contact_id, {}).get("email", ""),
                        "overdue": bool(not t.done and t.due_at and t.due_at < _now())}
                       for t in rows]}


@router.post("/crm/tasks")
async def crm_create_task(body: CrmTaskIn,
                          auth: AuthContext = Depends(_erp_admin),
                          db=Depends(get_db_erp)):
    c = await _crm_contact(db, auth.tenant_id, body.contact_id)
    due = _parse_crm_datetime(body.due_at)
    t = CrmTask(tenant_id=auth.tenant_id, contact_id=body.contact_id,
                task_type=body.task_type, priority=body.priority,
                due_at=due, note=body.note)
    db.add(t)
    await db.flush()
    record_audit(db, auth, action="crm.task.create", entity_type="crm_task",
                 entity_id=t.id, after={"contact_id": t.contact_id, "done": t.done})
    await db.commit()
    await db.refresh(t)
    return {"ok": True, "task": _task_public(t)}


@router.patch("/crm/tasks/bulk")
async def crm_bulk_update_tasks(body: CrmTaskBulkUpdate,
                                auth: AuthContext = Depends(_erp_admin), db=Depends(get_db_erp)):
    rows = (await db.scalars(select(CrmTask).where(
        CrmTask.tenant_id == auth.tenant_id,
        CrmTask.id.in_(body.task_ids)))).all()
    if len(rows) != len(body.task_ids):
        raise HTTPException(404, "one or more tasks not found")
    for task in rows:
        _crm_require_active(task, "task")
        before = {"done": task.done}
        task.done = body.done
        record_audit(db, auth, action="crm.task.complete" if body.done else "crm.task.reopen",
                     entity_type="crm_task", entity_id=task.id, before=before,
                     after={"done": task.done})
    await db.commit()
    return {"ok": True, "updated": len(rows), "task_ids": body.task_ids, "done": body.done}


@router.patch("/crm/tasks/{task_id}")
async def crm_update_task(task_id: str, body: CrmTaskUpdate,
                          auth: AuthContext = Depends(_erp_admin),
                          db=Depends(get_db_erp)):
    t = await db.scalar(select(CrmTask).where(
        CrmTask.id == task_id, CrmTask.tenant_id == auth.tenant_id))
    if not t:
        raise HTTPException(404, "task not found")
    _crm_require_active(t, "task")
    values = body.model_dump(exclude_unset=True)
    if "contact_id" in values:
        if not values["contact_id"]:
            raise HTTPException(422, "contact_id cannot be empty")
        await _crm_contact(db, auth.tenant_id, values["contact_id"])
    if "due_at" in values:
        values["due_at"] = _parse_crm_datetime(values["due_at"])
    before = {field: _crm_audit_value(getattr(t, field)) for field in values}
    for field, value in values.items():
        setattr(t, field, value)
    record_audit(db, auth, action="crm.task.update", entity_type="crm_task",
                 entity_id=t.id, before=before,
                 after={field: _crm_audit_value(getattr(t, field)) for field in values})
    await db.commit()
    await db.refresh(t)
    contact = await db.scalar(select(CrmContact).where(
        CrmContact.tenant_id == auth.tenant_id, CrmContact.id == t.contact_id))
    return {"ok": True, "task": {**_task_public(t),
                                   "contact_name": contact.name if contact else "",
                                   "contact_email": contact.email if contact else "",
                                   "overdue": bool(not t.done and t.due_at and t.due_at < _now())}}


@router.post("/crm/tasks/{task_id}/archive")
async def crm_archive_task(task_id: str, auth: AuthContext = Depends(_erp_admin), db=Depends(get_db_erp)):
    task = await db.scalar(select(CrmTask).where(CrmTask.id == task_id, CrmTask.tenant_id == auth.tenant_id))
    if not task: raise HTTPException(404, "task not found")
    task.archived_at = task.archived_at or _now()
    record_audit(db, auth, action="crm.task.archive", entity_type="crm_task", entity_id=task.id,
                 after={"archived_at": task.archived_at.isoformat()})
    await db.commit(); await db.refresh(task)
    return {"ok": True, "task": _task_public(task)}


@router.post("/crm/tasks/{task_id}/restore")
async def crm_restore_task(task_id: str, auth: AuthContext = Depends(_erp_admin), db=Depends(get_db_erp)):
    task = await db.scalar(select(CrmTask).where(CrmTask.id == task_id, CrmTask.tenant_id == auth.tenant_id))
    if not task: raise HTTPException(404, "task not found")
    task.archived_at = None
    record_audit(db, auth, action="crm.task.restore", entity_type="crm_task", entity_id=task.id,
                 after={"archived_at": None})
    await db.commit(); await db.refresh(task)
    return {"ok": True, "task": _task_public(task)}


async def _crm_overview_legacy(auth: AuthContext = Depends(_erp_operator),
                               db=Depends(get_db_erp)):
    """CRM 运营总览：联系人、任务、活动和销售预测指标。"""
    tid = auth.tenant_id
    total = await db.scalar(select(func.count()).select_from(
        select(CrmContact).where(CrmContact.tenant_id == tid,
                                  CrmContact.archived_at.is_(None)).subquery()))
    at_risk = await db.scalar(select(func.count()).select_from(
        select(CrmContact).where(CrmContact.tenant_id == tid,
                                 CrmContact.archived_at.is_(None),
                                 CrmContact.health_score < 50).subquery()))
    by_status = (await db.execute(select(CrmContact.status, func.count())
                   .where(CrmContact.tenant_id == tid,
                          CrmContact.archived_at.is_(None))
                   .group_by(CrmContact.status))).all()
    open_tasks = await db.scalar(select(func.count()).select_from(
        select(CrmTask).where(CrmTask.tenant_id == tid,
                              CrmTask.archived_at.is_(None),
                              CrmTask.done.is_(False)).subquery()))
    overdue_tasks = await db.scalar(select(func.count()).select_from(
        select(CrmTask).where(CrmTask.tenant_id == tid,
                              CrmTask.archived_at.is_(None),
                              CrmTask.done.is_(False),
                              CrmTask.due_at < _now()).subquery()))
    recent_rows = (await db.scalars(select(CrmInteraction).where(
        CrmInteraction.tenant_id == tid, CrmInteraction.voided_at.is_(None))
        .order_by(CrmInteraction.occurred_at.desc(), CrmInteraction.created_at.desc(),
                  CrmInteraction.id.desc()).limit(10))).all()
    recent_contact_ids = {i.contact_id for i in recent_rows if i.contact_id}
    recent_contacts = (await db.scalars(select(CrmContact).where(
        CrmContact.tenant_id == tid, CrmContact.archived_at.is_(None),
        CrmContact.id.in_(recent_contact_ids)))).all() if recent_contact_ids else []
    contact_names = {c.id: c.name or c.email for c in recent_contacts}
    recent_activities = [{**_interaction_public(i),
                          "contact_name": contact_names.get(i.contact_id, "")}
                         for i in recent_rows]
    currency_rows = (await db.execute(select(
        CrmDeal.currency,
        func.coalesce(func.sum(CrmDeal.amount_cents), 0),
        func.coalesce(func.sum(CrmDeal.amount_cents * CrmDeal.probability_bps), 0),
    ).join(CrmPipelineStage, and_(
        CrmPipelineStage.tenant_id == CrmDeal.tenant_id,
        CrmPipelineStage.pipeline_id == CrmDeal.pipeline_id,
        CrmPipelineStage.key == CrmDeal.stage,
    )).where(
        CrmDeal.tenant_id == tid, CrmDeal.archived_at.is_(None),
        CrmPipelineStage.closed_state == "open",
        CrmPipelineStage.archived_at.is_(None),
    ).group_by(CrmDeal.currency))).all()
    pipeline_by_currency = {
        str(currency or "UNKNOWN"): {
            "open_pipeline_cents": int(amount or 0),
            "weighted_forecast_cents": int(weighted or 0) // 10000,
        }
        for currency, amount, weighted in currency_rows
    }
    currencies = sorted(pipeline_by_currency)
    # Preserve scalar fields only for the unambiguous single-currency case.
    legacy = pipeline_by_currency[currencies[0]] if len(currencies) == 1 else None
    open_pipeline_cents = legacy["open_pipeline_cents"] if legacy else 0
    weighted_forecast_cents = legacy["weighted_forecast_cents"] if legacy else 0
    return {"total_contacts": int(total or 0), "at_risk": int(at_risk or 0),
            "open_tasks": int(open_tasks or 0),
            "overdue_tasks": int(overdue_tasks or 0),
            "open_pipeline_cents": open_pipeline_cents,
            "weighted_forecast_cents": weighted_forecast_cents,
            "currencies": currencies,
            "pipeline_by_currency": pipeline_by_currency,
            "recent_activities": recent_activities,
            "by_status": {s: int(n) for s, n in by_status}}


@router.get("/crm/overview")
async def crm_overview(auth: AuthContext = Depends(_erp_operator),
                       db=Depends(get_db_erp)):
    # The current ADS CRM contract only contains the original four fields;
    # operational dashboard fields (overdue tasks, activities and forecast)
    # must come from the tenant-scoped OLTP projection until ADS is extended.
    return await _crm_overview_legacy(auth, db)


# ============================================================
# C1-4 搜索同义词：Catalog 持有数据，ERP 仅消费内部 RPC DTO
# ============================================================
class ShopSearchSynonymIn(BaseModel):
    term: str
    aliases: list[str] = []


def _search_synonym_public(row) -> dict:
    if isinstance(row, dict):
        return {
            "id": row.get("id", ""),
            "term": row.get("term", ""),
            "aliases": list(row.get("aliases") or []),
            "created_at": row.get("created_at"),
        }
    return {
        "id": row.id,
        "term": row.term,
        "aliases": list(row.aliases or []),
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


@router.get("/shop/search-synonyms")
async def list_shop_search_synonyms(auth: AuthContext = Depends(get_auth)):
    rows = await catalog_client.list_synonyms(auth.tenant_id)
    return {"synonyms": [_search_synonym_public(row) for row in rows]}


@router.post("/shop/search-synonyms")
async def upsert_shop_search_synonym(req: ShopSearchSynonymIn,
                                     auth: AuthContext = Depends(_erp_admin)):
    row = await catalog_client.upsert_synonym(
        tenant_id=auth.tenant_id, term=req.term, aliases=req.aliases)
    return _search_synonym_public(row)


@router.delete("/shop/search-synonyms/{synonym_id}")
async def delete_shop_search_synonym(synonym_id: str,
                                     auth: AuthContext = Depends(_erp_admin)):
    return await catalog_client.delete_synonym(
        tenant_id=auth.tenant_id, synonym_id=synonym_id)


@router.post('/products/{product_id}/delivery-file')
async def upload_delivery_file(product_id: str, file: UploadFile,
                               auth: AuthContext = Depends(_erp_operator), db=Depends(get_db_erp)):
    import hashlib
    import re
    from MAPstore.services.sale_policy import policy
    product = await _product_or_404(db, auth.tenant_id, product_id)
    cfg = policy(product.get('sale_policy'))
    if cfg.kind not in {'digital', 'subscription'}:
        raise HTTPException(422, 'delivery files require a digital or subscription product')
    data = await file.read(10 * 1024 * 1024 + 1)
    if not data or len(data) > 10 * 1024 * 1024:
        raise HTTPException(413, 'delivery file must be between 1 byte and 10 MB')
    name = re.sub(r'[^\w. -]', '_', file.filename or 'download')[:180]
    key = f'deliverables/{auth.tenant_id}/{_uuid.uuid4().hex}'
    await object_storage.put(key, data, 'application/octet-stream')
    cfg.digital_key, cfg.digital_name, cfg.digital_sha256 = key, name, hashlib.sha256(data).hexdigest()
    # Immutable keys retain purchased versions when the merchant replaces a file.
    await catalog_client.update_product(tenant_id=auth.tenant_id, product_id=product_id,
        patch={'sale_policy': cfg.model_dump(mode='json')}, db=db)
    return {'ok': True, 'name': name, 'bytes': len(data), 'sale_policy': cfg.model_dump(mode='json')}


@router.post('/products/{product_id}/compliance-files')
async def upload_compliance_file(product_id: str, file: UploadFile,
                                 auth: AuthContext = Depends(_erp_operator), db=Depends(get_db_erp)):
    import hashlib
    import re
    await _product_or_404(db, auth.tenant_id, product_id)
    content = await file.read(10 * 1024 * 1024 + 1)
    if not content or len(content) > 10 * 1024 * 1024:
        raise HTTPException(413, 'document must be between 1 byte and 10 MB')
    key = f'certificates/{auth.tenant_id}/{_uuid.uuid4().hex}'
    name = re.sub(r'[^\w. -]', '_', file.filename or 'document')[:180]
    await object_storage.put(key, content, 'application/octet-stream')
    return {'document_key': key, 'document_sha256': hashlib.sha256(content).hexdigest(), 'document_name': name}


@router.get('/products/{product_id}/compliance-files/{document_id}')
async def download_compliance_file(product_id: str, document_id: str, tenant_id: str = '',
                                   auth: AuthContext = Depends(get_auth), db=Depends(get_db_erp)):
    import hashlib
    from urllib.parse import quote
    tid = tenant_id or auth.tenant_id
    if tid != auth.tenant_id and not auth.is_platform_admin:
        raise HTTPException(404, 'product not found')
    product = await _product_or_404(db, tid, product_id)
    key = f'certificates/{tid}/{document_id}'
    cert = next((c for c in product.get('certifications', []) if c.get('document_key') == key), None)
    if not cert:
        raise HTTPException(404, 'document not found')
    content = await object_storage.get(key)
    if hashlib.sha256(content).hexdigest() != cert.get('document_sha256'):
        raise HTTPException(503, 'document integrity check failed')
    return Response(content, media_type='application/octet-stream', headers={
        'Content-Disposition': "attachment; filename*=UTF-8''" + quote(cert.get('document_name') or 'document'),
        'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'})
