"""shop-erp 微服务 —— 一站式跨境电商运营服务（对标店小秘）。

独立 FastAPI 应用，对外提供 /v1/erp/* 商户运营能力（产品/库存/采购/采集/
搬家/刊登/打单/统计）。ERP 只连接自己的物理库；商品与订单事实通过内部 RPC
访问 Catalog / Order，跨库库存写通过事务 outbox 重试。
可选的文案/分析 LLM 增强由 ``ERP_AI_ENABLED`` 控制，失败只回退规则，
不属于 Agent 平台依赖。独立 Agent 与电商之间只经已认证的内部 MCP 通信。

启动：uvicorn MAPstore.services.shop_erp.main:app --port 8040
"""
from contextlib import asynccontextmanager
import asyncio
import mimetypes
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, RedirectResponse, Response
from starlette.middleware.trustedhost import TrustedHostMiddleware

from MAPstore.core.config import settings
from MAPstore.core.db_bindings import ERP
from MAPstore.core.database import check_database_readiness, dispose_engines
from MAPstore.core.redis_client import get_redis
from MAPstore.core.tracing import setup_tracing
from MAPstore.core.http_contract import install_http_contract
from MAPstore.core.security import BodySizeLimitMiddleware, SecurityHeadersMiddleware
from MAPstore.services.shop_erp import api as erp_api
# MCP is the sole optional Agent↔commerce boundary.  It is deliberately kept
# as a narrow adapter; the commerce app never imports the Agent/Workflow
# service or its routers.
from MAPstore.services.shop_erp import mcp_server as erp_mcp
from MAPstore.services.shop_erp import promo_rules_api
from MAPstore.services.shop_erp import openapi as erp_openapi
from MAPstore.services.shop_erp import order_operations_api
from MAPstore.services.shop_erp import webhooks as erp_webhooks
from MAPstore.services.shop_erp import merchant_api as erp_merchant_api
from MAPstore.services.shop_erp import inventory_integrity_api
from MAPstore.services.shop_erp import inventory_internal_api
from MAPstore.services.shop_erp import events_internal_api
from MAPstore.services.shop_erp import connector_api
from MAPstore.services.shop_erp import notifications_internal_api
from MAPstore.services.shop_erp import data_transfer_api
from MAPstore.services.shop_erp import storefront_internal_api
from MAPstore.services.shop_erp import opening_readiness_api
from MAPstore.services.shop_erp import apac_market_api
from MAPstore.services.shop_erp import membership_b2b_api
from MAPstore.services.shop_erp import reports_api
from MAPstore.services.shop_erp import marketing_api
from MAPstore.services.shop_erp import customer_internal_api
from MAPstore.services.shop_erp import fulfillment_rules_api
from MAPstore.services.shop_erp import yunexpress_api
from MAPstore.services.shop_erp import trade_documents_api
from MAPstore.services.shop_erp.events import load_signal_provenance_mapper, outbox_loop
from MAPstore.services.shop_erp.customer_sync import customer_sync_loop
from MAPstore.services.shop_erp.supplier_follow_up import follow_up_loop
from MAPstore.services.shop_erp.purchase_tracking import purchase_tracking_loop
from MAPstore.services.shop_erp.stock_sync import stock_sync_loop
from MAPstore.services.shop_erp.apac_market import notification_dispatch_loop
from MAPstore.services.shop_erp.domain_events_shadow import domain_events_shadow_loop
from MAPstore.services.shop_erp.fulfillment_saga import fulfillment_saga_loop
from MAPstore.services.shop_erp.marketing_service import marketing_tick_loop
from MAPstore.services.shop_erp.storefront_publishing import storefront_publication_loop


@asynccontextmanager
async def lifespan(app: FastAPI):
    load_signal_provenance_mapper()  # opted-in owner scopes fail before startup IO
    setup_tracing("shop-erp")
    # Nacos 注册中心（NACOS_ENABLED=true 时生效）
    from MAPstore.core.nacos_registry import deregister_app, register_app
    nacos_handle = register_app(app, "shop-erp", port=8040)
    worker = asyncio.create_task(outbox_loop())
    follow_up = asyncio.create_task(follow_up_loop())
    tracking = asyncio.create_task(purchase_tracking_loop())
    stock_sync = asyncio.create_task(stock_sync_loop())
    notifications = asyncio.create_task(notification_dispatch_loop())
    webhook_worker = asyncio.create_task(
        erp_webhooks.webhook_dispatch_loop())
    shadow_worker = asyncio.create_task(domain_events_shadow_loop())
    customer_worker = asyncio.create_task(customer_sync_loop())
    fulfillment_worker = asyncio.create_task(fulfillment_saga_loop())
    marketing_worker = asyncio.create_task(marketing_tick_loop())
    storefront_publication_worker = asyncio.create_task(storefront_publication_loop())
    try:
        yield
    finally:
        worker.cancel()
        follow_up.cancel()
        tracking.cancel()
        stock_sync.cancel()
        notifications.cancel()
        webhook_worker.cancel()
        shadow_worker.cancel()
        customer_worker.cancel()
        fulfillment_worker.cancel()
        marketing_worker.cancel()
        storefront_publication_worker.cancel()
        await asyncio.gather(worker, follow_up, tracking, stock_sync,
                             notifications,
                             webhook_worker,
                             shadow_worker,
                             customer_worker, fulfillment_worker,
                             marketing_worker, storefront_publication_worker,
                             return_exceptions=True)
        try:
            deregister_app(nacos_handle)
        finally:
            await dispose_engines(ERP)


app = FastAPI(title="MAP Shop ERP Service", version="1.0.0",
              lifespan=lifespan)
install_http_contract(app)

app.add_middleware(SecurityHeadersMiddleware)
from MAPstore.services.shop_erp.upload_limit import DeliveryBodyLimitMiddleware
app.add_middleware(DeliveryBodyLimitMiddleware)
if settings.ENV == "production":
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=[*settings.TRUSTED_HOSTS, "shop-erp"],
    )
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["Authorization", "Content-Type", "X-Request-Id", "X-Correlation-Id", "X-Tenant-Id", "Last-Event-ID", "X-Client"],
)

app.include_router(erp_api.router)
app.include_router(erp_mcp.router)  # optional MCP adapter; no Agent dependency
app.include_router(promo_rules_api.router)
app.include_router(erp_openapi.router)
app.include_router(erp_webhooks.router)
app.include_router(erp_merchant_api.router)
app.include_router(inventory_integrity_api.router)
app.include_router(inventory_internal_api.router)
app.include_router(events_internal_api.router)
app.include_router(connector_api.router)
app.include_router(notifications_internal_api.router)
app.include_router(data_transfer_api.router)
app.include_router(storefront_internal_api.router)
app.include_router(opening_readiness_api.router)
# Strict E2/E3 replacement routes are mounted before the legacy APAC facade;
# E1 notification and E4 APAC routes remain provided by apac_market_api.
app.include_router(membership_b2b_api.customers_router)
app.include_router(membership_b2b_api.b2b_router)
app.include_router(customer_internal_api.router)
app.include_router(apac_market_api.notifications_router)
# E2 membership and E3 B2B are served by the strict routers above; keeping the
# legacy routers mounted here would publish duplicate paths and ambiguous
# OpenAPI operations.  Their E1/E4 siblings remain mounted below.
app.include_router(apac_market_api.payments_router)
app.include_router(apac_market_api.tax_router)
app.include_router(apac_market_api.carriers_router)
app.include_router(apac_market_api.setup_router)
app.include_router(order_operations_api.router)
app.include_router(reports_api.router)
app.include_router(marketing_api.router)
app.include_router(marketing_api.internal_router)
app.include_router(fulfillment_rules_api.router)
app.include_router(yunexpress_api.router)
app.include_router(trade_documents_api.router)


_ERP_STATIC_ROOT = (Path(__file__).resolve().parents[2] / "static" / "erp").resolve()


def _erp_static_file(rest: str) -> Path:
    if ".." in Path(rest).parts:
        raise HTTPException(404, "not found")
    target = (_ERP_STATIC_ROOT / rest).resolve()
    if not target.is_relative_to(_ERP_STATIC_ROOT):
        raise HTTPException(404, "not found")
    if rest and target.is_file():
        return target
    if rest and Path(rest).suffix:
        raise HTTPException(404, "not found")
    entry = _ERP_STATIC_ROOT / "index.html"
    if not entry.is_file():
        raise HTTPException(404, "not found")
    return entry


@app.get("/erp", include_in_schema=False)
@app.head("/erp", include_in_schema=False)
async def erp_entry():
    return RedirectResponse("/erp/")


def _erp_static_headers(target: Path) -> dict[str, str]:
    # A cached SPA entry can reference chunks removed by a newer build.
    return {"Cache-Control": "no-cache"} if target.name == "index.html" else {}


@app.get("/erp/{rest:path}", include_in_schema=False)
async def erp_spa(rest: str):
    target = _erp_static_file(rest)
    return FileResponse(target, headers=_erp_static_headers(target))


@app.head("/erp/{rest:path}", include_in_schema=False)
async def erp_spa_head(rest: str):
    target = _erp_static_file(rest)
    media_type, _ = mimetypes.guess_type(target.name)
    headers = {**_erp_static_headers(target), "Content-Length": str(target.stat().st_size)}
    if media_type:
        headers["Content-Type"] = media_type
    return Response(status_code=200, headers=headers)


@app.get("/healthz")
async def healthz():
    return {"ok": True}


@app.get("/readyz")
async def readyz():
    await check_database_readiness(ERP)
    try:
        await (await get_redis()).ping()
    except Exception as exc:
        raise HTTPException(503, "dependencies unavailable") from exc
    return {"ok": True}
