"""shop-order 微服务 —— 订单 / 支付 / 退款 / 退货 / 地址 / 优惠券。

独立 FastAPI 应用，对外提供 /v1/shop/* 交易链路能力。
订单服务使用 ORDER 专属数据库；跨域商品、库存与平台身份均经 RPC/DTO 访问。

启动：uvicorn MAPstore.services.shop_order.main:app --port 8011
"""
from contextlib import asynccontextmanager
import asyncio

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.config import settings
from app.observability.tracing import setup_tracing
from app.security.hardening import BodySizeLimitMiddleware, SecurityHeadersMiddleware
from MAPstore.services.shop_order import api as order_api
from MAPstore.services.shop_order.erp_stock_outbox import stock_outbox_loop
from MAPstore.services.shop_order.domain_event_outbox import domain_event_loop


@asynccontextmanager
async def lifespan(app: FastAPI):
    from MAPstore.backend.platform_services.payment.channels import startup_self_check
    await startup_self_check()
    setup_tracing("shop-order")
    # Nacos 注册中心（NACOS_ENABLED=true 时生效）
    from app.infra.nacos_registry import deregister_app, register_app
    nacos_handle = register_app(app, "shop-order", port=8011)
    worker = asyncio.create_task(stock_outbox_loop())
    domain_worker = asyncio.create_task(domain_event_loop())
    try:
        yield
    finally:
        worker.cancel()
        domain_worker.cancel()
        await asyncio.gather(worker, domain_worker, return_exceptions=True)
    deregister_app(nacos_handle)


app = FastAPI(title="MAP Shop Order Service", version="1.0.0",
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

app.include_router(order_api.router)

# 内部端点：仅服务间可调（X-Internal-Token），Ingress 不路由 /internal/*
from MAPstore.services.shop_order import internal_api as order_internal  # noqa: E402
app.include_router(order_internal.router)
from MAPstore.services.shop_order import erp_internal_api as erp_order_internal  # noqa: E402
app.include_router(erp_order_internal.router)
from MAPstore.services.shop_order import platform_admin_api  # noqa: E402
app.include_router(platform_admin_api.router)


@app.get("/healthz")
async def healthz():
    return {"ok": True}
