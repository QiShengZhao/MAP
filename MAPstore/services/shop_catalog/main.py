"""shop-catalog 微服务 —— 商品目录（分类 / 商品 / 规格 / 评价 / 图片）。

独立 FastAPI 应用，对外提供 /v1/shop/* 商品浏览与评价能力。
数据库与平台共享（应用层拆分），复用 backend 的模型与基础设施。

启动：uvicorn MAPstore.services.shop_catalog.main:app --port 8010
"""
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.config import settings
from app.observability.tracing import setup_tracing
from app.security.hardening import BodySizeLimitMiddleware, SecurityHeadersMiddleware
from MAPstore.services.shop_catalog import api as catalog_api
from MAPstore.services.shop_catalog import product_model_api, storefront_api, ugc_api


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_tracing("shop-catalog")
    # Nacos 注册中心（NACOS_ENABLED=true 时生效）
    from app.infra.nacos_registry import deregister_app, register_app
    nacos_handle = register_app(app, "shop-catalog", port=8010)
    yield
    deregister_app(nacos_handle)


app = FastAPI(title="MAP Shop Catalog Service", version="1.0.0",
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

app.include_router(catalog_api.router)
app.include_router(product_model_api.erp_router)
app.include_router(product_model_api.public_router)
app.include_router(storefront_api.erp_router)
app.include_router(storefront_api.public_router)
app.include_router(ugc_api.erp_router)
app.include_router(ugc_api.public_router)

# 内部端点：仅服务间可调（X-Internal-Token），Ingress 不路由 /internal/*
from MAPstore.services.shop_catalog import internal_api as catalog_internal  # noqa: E402
app.include_router(catalog_internal.router)


@app.get("/healthz")
async def healthz():
    return {"ok": True}
