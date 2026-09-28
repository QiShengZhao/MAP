"""shop-support 微服务 —— 电商客服工单服务。

独立 FastAPI 应用，对外提供 /v1/support/*（登录用户 + 访客工单）。
数据库会话路由归 Commerce 持有；ORM Base、身份、Redis、观测与发现仍依赖共享平台代码。

启动：uvicorn MAPstore.services.shop_support.main:app --port 8020
"""
from contextlib import asynccontextmanager
import asyncio

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from MAPstore.core.config import settings
from MAPstore.core.db_bindings import SUPPORT
from MAPstore.core.database import (
    check_database_readiness, dispose_engines)
from MAPstore.core.redis_client import get_redis
from MAPstore.core.tracing import setup_tracing
from MAPstore.core.http_contract import install_http_contract
from MAPstore.core.security import BodySizeLimitMiddleware, SecurityHeadersMiddleware
from MAPstore.services.shop_support import api as support_api
from MAPstore.services.shop_support import desk_api, buyer_api
from MAPstore.services.shop_support import internal_api as support_internal
from MAPstore.services.shop_support.maintenance import sla_breach_loop


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_tracing("shop-support")
    # Nacos 注册中心（NACOS_ENABLED=true 时生效）
    from MAPstore.core.nacos_registry import deregister_app, register_app
    nacos_handle = register_app(app, "shop-support", port=8012)
    sla_worker = asyncio.create_task(sla_breach_loop())
    try:
        yield
    finally:
        sla_worker.cancel()
        await asyncio.gather(sla_worker, return_exceptions=True)
        try:
            deregister_app(nacos_handle)
        finally:
            await dispose_engines(SUPPORT)


app = FastAPI(title="MAP Shop Support Service", version="1.0.0",
              lifespan=lifespan)
install_http_contract(app)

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
    await check_database_readiness(SUPPORT)
    try:
        await (await get_redis()).ping()
    except Exception as exc:
        raise HTTPException(503, "dependencies unavailable") from exc
    return {"ok": True}
