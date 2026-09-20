"""Isolated real service mesh for desktop platform review governance acceptance."""
from __future__ import annotations

import asyncio
import os
import signal
import tempfile
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

os.environ.update(
    ENV="test", EVENT_BUS="redis", SANDBOX_BACKEND="local",
    JWT_SECRET="after-sales-readiness-local-secret-32-bytes",
    JWT_ACTIVE_KID="after-sales-readiness", DATABASE_URL="sqlite+aiosqlite:///:memory:",
    DB_ALLOW_SHARED_FALLBACK="true", ANALYTICS_PG_FALLBACK_ENABLED="true",
    REQUIRE_EMAIL_CODE="false", STRIPE_SHOP_KEY="sk_test_after_sales_readiness",
)

import fakeredis.aioredis
import httpx
import uvicorn
from httpx import ASGITransport
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy import select

from thor_platform.config import settings
from thor.domain.models import SellerShop, User
from thor_platform.db_base import Base
from thor_platform.db_bindings import LOGICAL_DBS, PLATFORM, TABLE_DB
from MAPstore.backend.domain import (  # noqa: F401
    c4_product_model, c5_storefront_models, c6_ugc_models, catalog_models,
    commerce_order_models, d3_inventory_integrity, d4_openapi_models,
    e1_notifications, e2_customers, e3_b2b, e4_apac, erp_models,
    fulfillment_saga_models, order_event_models, support_models,
)
from MAPstore.backend.domain.commerce_order_models import (
    Order, OrderItem, RefundRequest, ReturnRequest,
)
from MAPstore.backend.domain.catalog_models import Product, ProductReview


PORT = int(os.getenv("PLATFORM_REVIEW_GOVERNANCE_API_PORT", "8327"))
FRONTEND_PORT = int(os.getenv("PLATFORM_REVIEW_GOVERNANCE_FRONTEND_PORT", "5327"))
PASSWORD = "Str0ng!Passw0rd"
MERCHANTS = (
    ("platform-review-a@example.com", "Platform Review Merchant A", "platform-review-a"),
    ("platform-review-b@example.com", "Platform Review Merchant B", "platform-review-b"),
)
PLATFORM_ADMIN = ("platform-review-admin@example.com", "Platform Review Admin")


async def _return(value):
    return value


async def _seed_cases(session, tenant_id: str, prefix: str, *, full: bool):
    statuses = ("pending", "approved", "rejected") if full else ("rejected",)
    orders = []
    for index, status in enumerate(statuses):
        order = Order(
            tenant_id=f"{prefix}-buyer-{index}", seller_tenant_id=tenant_id,
            user_id=f"{prefix}-user-{index}", order_no=f"{prefix}-order-{index}",
            status="paid", total_cents=1000,
        )
        orders.append(order)
        session.add(order)
    await session.flush()
    session.add_all([
        RefundRequest(
            tenant_id=tenant_id, user_id=order.user_id, order_id=order.id,
            status=status, amount_cents=100,
        )
        for order, status in zip(orders, statuses)
    ])
    return_orders = orders if full else orders[:1]
    return_statuses = ("requested", "approved", "rejected") if full else ("approved",)
    session.add_all([
        ReturnRequest(
            tenant_id=tenant_id, user_id=order.user_id, order_id=order.id,
            rma_no=f"RMA-{prefix}-{index}", status=status,
            return_address={"line1": "100 After Sales Road", "city": "Shenzhen", "country": "CN"},
        )
        for index, (order, status) in enumerate(zip(return_orders, return_statuses))
    ])
    if full:
        session.add(Order(
            tenant_id=f"{prefix}-buyer-order-only", seller_tenant_id=tenant_id,
            user_id=f"{prefix}-order-only", order_no=f"{prefix}-order-only",
            status="refunded", total_cents=1000,
        ))
    product = Product(tenant_id=tenant_id, slug=f"{prefix}-review-product",
                      name=f"{prefix} review product", price_cents=1000,
                      currency="USD", active=True)
    session.add(product)
    await session.flush()
    review_statuses = ("pending", "published", "rejected", "pending", "published")
    for index, review_status in enumerate(review_statuses if full else ("pending", "published")):
        purchase_status = ("delivered", "paid", "pending_payment", "delivered", "delivered")[index]
        review_user = f"{prefix}-review-user-{index}"
        order_user = f"{prefix}-review-other-user-{index}" if index == 3 else review_user
        order = Order(
            tenant_id=f"{prefix}-buyer-tenant-{index}",
            seller_tenant_id=(f"{prefix}-other-seller" if index == 4 else tenant_id),
            user_id=order_user, order_no=f"{prefix}-review-order-{index}",
            status=purchase_status, total_cents=1000,
            paid_at=datetime.utcnow() if purchase_status != "pending_payment" else None,
        )
        session.add(order)
        await session.flush()
        item = OrderItem(
            tenant_id=order.tenant_id, order_id=order.id, product_id=product.id,
            product_name=product.name, unit_price_cents=1000, qty=1,
            variant_sku="",
        )
        session.add(item)
        await session.flush()
        session.add(ProductReview(
            tenant_id=tenant_id, product_id=product.id,
            user_id=review_user, order_id=order.id, order_item_id=item.id, rating=4,
            title=f"{prefix} review {index}", body=f"real review body {prefix} {index}",
            display_name=f"Buyer {index}", status=review_status,
        ))


async def main() -> None:
    from app import main as platform_main
    from thor_platform import db, redis_client
    from MAPstore.services import shop_common as shop_common_mod
    from MAPstore.services.shop_catalog.main import app as catalog_app
    from MAPstore.services.shop_order.main import app as order_app
    from MAPstore.services.shop_support.main import app as support_app
    from MAPstore.services.shop_erp.main import app as erp_app
    from MAPstore.services.shop_erp import storefront_internal_api
    from agent.main import app as agent_app

    settings.CORS_ORIGINS = [f"http://127.0.0.1:{FRONTEND_PORT}"]
    settings.SECURE_COOKIES = False
    root = Path(tempfile.mkdtemp(prefix="map-after-sales-readiness-"))
    engines = {
        name: create_async_engine(f"sqlite+aiosqlite:///{root / f'{name}.db'}")
        for name in LOGICAL_DBS
    }
    for engine in engines.values():
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
    factories = {
        name: async_sessionmaker(engine, expire_on_commit=False)
        for name, engine in engines.items()
    }
    binds = {
        mapper.class_: engines[TABLE_DB.get(mapper.local_table.name, PLATFORM)]
        for mapper in Base.registry.mappers
    }
    factory = async_sessionmaker(
        engines[PLATFORM], binds=binds, expire_on_commit=False)
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)

    @asynccontextmanager
    async def session_factory():
        async with factory() as session:
            yield session

    async def get_db():
        async with factory() as session:
            yield session

    for key, value in {
        "PLATFORM_SERVICE_URL": "http://platform",
        "CATALOG_SERVICE_URL": "http://shop-catalog",
        "ORDER_SERVICE_URL": "http://shop-order",
        "SUPPORT_SERVICE_URL": "http://shop-support",
        "ERP_SERVICE_URL": "http://shop-erp",
        "AGENT_SERVICE_URL": "http://agent",
    }.items():
        setattr(settings, key, value)
    redis_client.get_redis = lambda: _return(redis)
    redis_client.redis_client = redis
    db.session_factory = session_factory
    db.SessionLocal = factory
    db.session_maker = lambda name: factories[name]
    db.get_db = get_db
    storefront_internal_api._raw_get_db = get_db
    shop_common_mod._shopid_locks = {}

    apps = {
        "platform": platform_main.app, "shop-catalog": catalog_app,
        "shop-order": order_app, "shop-support": support_app,
        "shop-erp": erp_app, "agent": agent_app,
    }
    real_async_client = httpx.AsyncClient

    class ServiceMesh(httpx.AsyncBaseTransport):
        def __init__(self):
            self.transports = {
                host: ASGITransport(app=app) for host, app in apps.items()
            }

        async def handle_async_request(self, request):
            transport = self.transports.get(request.url.host)
            if transport is None:
                raise httpx.ConnectError("isolated mesh has no route", request=request)
            return await transport.handle_async_request(request)

        async def aclose(self):
            for transport in self.transports.values():
                await transport.aclose()

    mesh = ServiceMesh()

    def mesh_client(*args, **kwargs):
        kwargs.setdefault("transport", mesh)
        return real_async_client(*args, **kwargs)

    httpx.AsyncClient = mesh_client
    server = uvicorn.Server(uvicorn.Config(
        platform_main.app, host="127.0.0.1", port=PORT,
        lifespan="off", log_level="warning"))
    task = asyncio.create_task(server.serve())
    for _ in range(100):
        if server.started:
            break
        await asyncio.sleep(0.05)
    if not server.started:
        raise RuntimeError("isolated ASGI listener did not start")
    try:
        async with real_async_client(
                base_url=f"http://127.0.0.1:{PORT}", trust_env=False) as client:
            for index, (email, tenant_name, slug) in enumerate(MERCHANTS):
                response = await client.post("/v1/auth/register", json={
                    "email": email, "password": PASSWORD,
                    "tenant_name": tenant_name,
                })
                if response.is_error:
                    raise RuntimeError(
                        f"local registration failed: {response.status_code}")
                tenant_id = response.json()["tenant_id"]
                async with factory() as session:
                    session.add(SellerShop(
                        tenant_id=tenant_id, store_name=tenant_name,
                        store_slug=slug, status="active"))
                    await _seed_cases(session, tenant_id, slug, full=index == 0)
                    await session.commit()
            if index == len(MERCHANTS) - 1:
                response = await client.post("/v1/auth/register", json={
                    "email": PLATFORM_ADMIN[0], "password": PASSWORD,
                    "tenant_name": PLATFORM_ADMIN[1],
                })
                if response.is_error:
                    raise RuntimeError(f"platform registration failed: {response.status_code}")
                async with factory() as session:
                    platform_user = await session.scalar(select(User).where(
                        User.email == PLATFORM_ADMIN[0]))
                    platform_user.is_platform_admin = True
                    await session.commit()
        print(
            f"READY ERP=http://127.0.0.1:{PORT} FRONTEND=http://127.0.0.1:{FRONTEND_PORT} "
            f"PASSWORD={PASSWORD} MERCHANT_A={MERCHANTS[0][0]} "
            f"MERCHANT_B={MERCHANTS[1][0]} PLATFORM_ADMIN={PLATFORM_ADMIN[0]} SQLITE={root}", flush=True)
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, stop.set)
        await stop.wait()
    finally:
        server.should_exit = True
        await task
        await mesh.aclose()
        await redis.aclose()
        httpx.AsyncClient = real_async_client
        for engine in engines.values():
            await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
