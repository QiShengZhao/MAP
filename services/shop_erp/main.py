"""shop-erp 微服务 —— 一站式跨境电商运营服务（对标店小秘，Agent 化）。

独立 FastAPI 应用，对外提供 /v1/erp/* 商户运营能力（产品/库存/采购/采集/
搬家/刊登/打单/统计），与电商微服务共用数据库，RLS 租户隔离。
Agent 智能点统一经 NewAPI 网关（NEWAPI_BASE_URL）调用，灰度开关 ERP_AI_ENABLED。

启动：uvicorn services.shop_erp.main:app --port 8040
"""
from contextlib import asynccontextmanager
import asyncio

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.config import settings
from app.observability.tracing import setup_tracing
from app.security.hardening import BodySizeLimitMiddleware, SecurityHeadersMiddleware
from services.shop_erp import api as erp_api
from services.shop_erp import workflow_api as erp_workflow_api
from services.shop_erp import mcp_server as erp_mcp
from services.shop_erp import promo_rules_api
from services.shop_erp import openapi as erp_openapi
from services.shop_erp import order_operations_api
from services.shop_erp import webhooks as erp_webhooks
from services.shop_erp import merchant_api as erp_merchant_api
from services.shop_erp import inventory_integrity_api
from services.shop_erp import data_transfer_api
from services.shop_erp import apac_market_api
from services.shop_erp import notifications_api
from services.shop_erp import membership_api
from services.shop_erp import b2b_api
from services.shop_erp.events import outbox_loop
from services.shop_erp.purchase_patrol import patrol_loop
from services.shop_erp.supplier_follow_up import follow_up_loop
from services.shop_erp.purchase_tracking import purchase_tracking_loop


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_tracing("shop-erp")
    # Nacos 注册中心（NACOS_ENABLED=true 时生效）
    from app.infra.nacos_registry import deregister_app, register_app
    nacos_handle = register_app(app, "shop-erp", port=8040)
    worker = asyncio.create_task(outbox_loop())
    patrol = asyncio.create_task(patrol_loop())
    follow_up = asyncio.create_task(follow_up_loop())
    tracking = asyncio.create_task(purchase_tracking_loop())
    webhook_worker = asyncio.create_task(
        erp_webhooks.webhook_dispatch_loop())
    try:
        yield
    finally:
        worker.cancel()
        patrol.cancel()
        follow_up.cancel()
        tracking.cancel()
        webhook_worker.cancel()
        await asyncio.gather(worker, patrol, follow_up, tracking,
                             webhook_worker,
                             return_exceptions=True)
        deregister_app(nacos_handle)


app = FastAPI(title="MAP Shop ERP Service", version="1.0.0",
              lifespan=lifespan)

app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(BodySizeLimitMiddleware)
if settings.ENV == "production":
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.TRUSTED_HOSTS)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["Authorization", "Content-Type", "X-Tenant-Id", "Last-Event-ID", "X-Client"],
)

app.include_router(erp_api.router)
app.include_router(erp_workflow_api.router)
app.include_router(erp_mcp.router)  # MCP：编排 agent 调用 ERP 业务工具
app.include_router(promo_rules_api.router)
app.include_router(erp_openapi.router)
app.include_router(erp_webhooks.router)
app.include_router(erp_merchant_api.router)
app.include_router(inventory_integrity_api.router)
app.include_router(data_transfer_api.router)
app.include_router(apac_market_api.notifications_router)
app.include_router(apac_market_api.customers_router)
app.include_router(apac_market_api.b2b_router)
app.include_router(apac_market_api.payments_router)
app.include_router(apac_market_api.tax_router)
app.include_router(apac_market_api.carriers_router)
app.include_router(notifications_api.router)
app.include_router(membership_api.router)
app.include_router(b2b_api.router)
app.include_router(order_operations_api.router)


@app.get("/healthz")
async def healthz():
    return {"ok": True}
