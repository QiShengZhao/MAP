"""shop-catalog 微服务 —— 商品目录（分类 / 商品 / 规格 / 评价 / 图片）。

独立 FastAPI 应用，对外提供 /v1/shop/* 商品浏览与评价能力。
只连接 Catalog 独立数据库；平台租户/店铺信息通过内部 RPC 读取。

启动：uvicorn MAPstore.services.shop_catalog.main:app --port 8010
"""
from contextlib import asynccontextmanager
import asyncio

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from thor_platform.config import settings
from MAPstore.core.db_bindings import CATALOG
from thor.governance.readiness import check_readiness
from MAPstore.services.shop_catalog.ai_crawler import AICrawlerMiddleware
from thor_platform.observability.tracing import setup_tracing
from thor_platform.observability.http_contract import install_http_contract
from thor.security.hardening import BodySizeLimitMiddleware, SecurityHeadersMiddleware
from MAPstore.services.shop_catalog import api as catalog_api
from MAPstore.services.shop_catalog import content_products_api
from MAPstore.services.shop_catalog import seo as catalog_seo
from MAPstore.services.shop_catalog import product_model_api, storefront_api, ugc_api, offers_api, content_governance_api


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_tracing("shop-catalog")
    # Nacos 注册中心（NACOS_ENABLED=true 时生效）
    from thor_platform.nacos_registry import deregister_app, register_app
    nacos_handle = register_app(app, "shop-catalog", port=8010)
    signal_worker = None
    if settings.EVENT_SIGNAL_FEED_ENABLED:
        # Signals are Catalog-owned; their consumer must run with the Catalog
        # lifecycle, never inside the platform process.
        from thor.packs.commerce.event_signal_feed import event_signal_feed_loop
        signal_worker = asyncio.create_task(event_signal_feed_loop())
    try:
        yield
    finally:
        if signal_worker is not None:
            signal_worker.cancel()
            await asyncio.gather(signal_worker, return_exceptions=True)
        deregister_app(nacos_handle)


app = FastAPI(title="MAP Shop Catalog Service", version="1.0.0",
              lifespan=lifespan)
install_http_contract(app)

app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(BodySizeLimitMiddleware)
app.add_middleware(AICrawlerMiddleware)
if settings.ENV == "production":
    # Platform/peer RPCs arrive through Compose or Kubernetes service DNS.
    # Those internal hosts are not necessarily part of the public allow-list.
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=[*settings.TRUSTED_HOSTS, "shop-catalog"],
    )
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["Authorization", "Content-Type", "X-Request-Id", "X-Correlation-Id", "X-Tenant-Id", "Last-Event-ID", "X-Client"],
)

app.include_router(catalog_api.router)
app.include_router(content_products_api.public_router)
app.include_router(catalog_seo.router)
app.include_router(offers_api.router)
app.include_router(product_model_api.erp_router)
app.include_router(product_model_api.public_router)
app.include_router(storefront_api.erp_router)
app.include_router(storefront_api.platform_router)
app.include_router(storefront_api.public_router)
app.include_router(ugc_api.erp_router)
app.include_router(ugc_api.public_router)
app.include_router(content_governance_api.router)

# 内部端点：仅服务间可调（X-Internal-Token），Ingress 不路由 /internal/*
from MAPstore.services.shop_catalog import internal_api as catalog_internal  # noqa: E402
app.include_router(catalog_internal.router)
from MAPstore.services.shop_catalog import platform_admin_api  # noqa: E402
app.include_router(content_products_api.admin_router)
from MAPstore.services.shop_catalog import content_products_api

app.include_router(content_products_api.public_router)
app.include_router(content_products_api.admin_router)
app.include_router(platform_admin_api.router)


@app.get("/healthz")
async def healthz():
    return {"ok": True}


@app.get("/readyz")
async def readyz():
    return await check_readiness(CATALOG)
