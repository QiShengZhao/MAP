"""shop-support 微服务 —— 电商客服工单服务。

独立 FastAPI 应用，对外提供 /v1/support/*（登录用户 + 访客工单）。
数据库与平台共享（应用层拆分），复用 backend 的模型与基础设施。

启动：uvicorn MAPstore.services.shop_support.main:app --port 8020
"""
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from thor_platform.config import settings
from MAPstore.core.db_bindings import SUPPORT
from thor.governance.readiness import check_readiness
from thor_platform.observability.tracing import setup_tracing
from thor.security.hardening import BodySizeLimitMiddleware, SecurityHeadersMiddleware
from MAPstore.services.shop_support import api as support_api
from MAPstore.services.shop_support import desk_api, buyer_api
from MAPstore.services.shop_support import internal_api as support_internal


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_tracing("shop-support")
    # Nacos 注册中心（NACOS_ENABLED=true 时生效）
    from thor_platform.nacos_registry import deregister_app, register_app
    nacos_handle = register_app(app, "shop-support", port=8012)
    yield
    deregister_app(nacos_handle)


app = FastAPI(title="MAP Shop Support Service", version="1.0.0",
              lifespan=lifespan)

app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(BodySizeLimitMiddleware)
if settings.ENV == "production":
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=[*settings.TRUSTED_HOSTS, "shop-support"],
    )
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["Authorization", "Content-Type", "X-Request-Id", "X-Correlation-Id", "X-Tenant-Id", "Last-Event-ID", "X-Client"],
)

app.include_router(buyer_api.router)
app.include_router(desk_api.router)
app.include_router(support_api.router)
app.include_router(support_api.shop_router)   # 前台联系表单 /v1/shop/contact
app.include_router(support_internal.router)


@app.get("/healthz")
async def healthz():
    return {"ok": True}


@app.get("/readyz")
async def readyz():
    return await check_readiness(SUPPORT)
