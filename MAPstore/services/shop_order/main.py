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

from thor_platform.config import settings
from MAPstore.core.db_bindings import ORDER
from thor.governance.readiness import check_readiness
from thor_platform.observability.tracing import setup_tracing
from thor_platform.observability.http_contract import install_http_contract
from thor.security.hardening import BodySizeLimitMiddleware, SecurityHeadersMiddleware
from MAPstore.services.shop_order import api as order_api
from MAPstore.services.shop_order import mcp_server as shop_mcp
from MAPstore.services.shop_order.erp_stock_outbox import stock_outbox_loop
from MAPstore.services.shop_order.domain_event_outbox import domain_event_loop
from MAPstore.services.shop_order.tracking_poll import tracking_poll_loop
from MAPstore.services.shop_order.maintenance import (
    abandoned_checkout_loop, checkout_saga_loop,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    from MAPstore.backend.platform_services.payment.channels import startup_self_check
    await startup_self_check()
    setup_tracing("shop-order")
    # Nacos 注册中心（NACOS_ENABLED=true 时生效）
    from thor_platform.nacos_registry import deregister_app, register_app
    nacos_handle = register_app(app, "shop-order", port=8011)
    worker = asyncio.create_task(stock_outbox_loop())
    domain_worker = asyncio.create_task(domain_event_loop())
    tracking_worker = asyncio.create_task(tracking_poll_loop())
    checkout_saga_worker = asyncio.create_task(checkout_saga_loop())
    abandoned_checkout_worker = asyncio.create_task(abandoned_checkout_loop())
    try:
        yield
    finally:
        worker.cancel()
        domain_worker.cancel()
        tracking_worker.cancel()
        checkout_saga_worker.cancel()
        abandoned_checkout_worker.cancel()
        await asyncio.gather(worker, domain_worker, tracking_worker,
                             checkout_saga_worker, abandoned_checkout_worker,
                             return_exceptions=True)
    deregister_app(nacos_handle)


app = FastAPI(title="MAP Shop Order Service", version="1.0.0",
              lifespan=lifespan)
install_http_contract(app)

app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(BodySizeLimitMiddleware)
if settings.ENV == "production":
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=[*settings.TRUSTED_HOSTS, "shop-order"],
    )
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["Authorization", "Content-Type", "X-Request-Id", "X-Correlation-Id", "Idempotency-Key", "X-Tenant-Id", "Last-Event-ID", "X-Client"],
)

app.include_router(order_api.router)
app.include_router(shop_mcp.router)  # 商城运营 MCP：只读订单事实的受控 Agent 接入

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


@app.get("/readyz")
async def readyz():
    # Buyer order confirmations and operational alerts are part of the
    # production transaction contract.  Missing SMTP must therefore keep this
    # service out of rotation instead of allowing paid orders to succeed with
    # a log-only notification fallback.
    return await check_readiness(ORDER, require_smtp=True,
                                 require_admin_recipients=True)
