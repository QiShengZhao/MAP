"""shop-catalog 微服务 —— 商品目录（分类 / 商品 / 规格 / 评价 / 图片）。

独立 FastAPI 应用，对外提供 /v1/shop/* 商品浏览与评价能力。
只连接 Catalog 独立数据库；平台租户/店铺信息通过内部 RPC 读取。

启动：uvicorn MAPstore.services.shop_catalog.main:app --port 8010
"""
from contextlib import asynccontextmanager
import asyncio

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from MAPstore.core.config import settings
from MAPstore.core.db_bindings import CATALOG
from MAPstore.core.database import check_database_readiness, dispose_engines
from MAPstore.core.redis_client import get_redis
from MAPstore.core.tracing import setup_tracing
from MAPstore.services.shop_catalog.ai_crawler import AICrawlerMiddleware
from MAPstore.core.http_contract import install_http_contract
from MAPstore.core.security import BodySizeLimitMiddleware, SecurityHeadersMiddleware
from MAPstore.services.shop_catalog import api as catalog_api
from MAPstore.services.shop_catalog import content_products_api
from MAPstore.services.shop_catalog import seo as catalog_seo
from MAPstore.services.shop_catalog import product_model_api, storefront_api, ugc_api, offers_api, content_governance_api
from MAPstore.services.shop_catalog.maintenance import low_stock_loop


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_tracing("shop-catalog")
    # Nacos 注册中心（NACOS_ENABLED=true 时生效）
    from MAPstore.core.nacos_registry import deregister_app, register_app
    nacos_handle = register_app(app, "shop-catalog", port=8010)
    low_stock_worker = asyncio.create_task(low_stock_loop())
    try:
        yield
    finally:
        low_stock_worker.cancel()
        await asyncio.gather(low_stock_worker, return_exceptions=True)
        try:
            deregister_app(nacos_handle)
        finally:
            await dispose_engines(CATALOG)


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
from MAPstore.services.shop_catalog import seller_api
app.include_router(seller_api.router)
app.include_router(seller_api.admin_router)
app.include_router(platform_admin_api.router)  # catch-all after specific shop routes
from MAPstore.services.shop_catalog import management_audit_api  # noqa: E402
app.include_router(management_audit_api.router)


@app.get("/healthz")
async def healthz():
    return {"ok": True}


@app.get("/readyz")
async def readyz():
    await check_database_readiness(CATALOG)
    try:
        await (await get_redis()).ping()
    except Exception as exc:
        raise HTTPException(503, "dependencies unavailable") from exc
    return {"ok": True}
