"""Isolated real Order API harness for buyer order/refund browser acceptance.

The successful refund receipt is a durable isolated database fact. This harness
does not call Stripe, create a payment session, send mail, or claim provider
payment evidence beyond that local row.
"""
from __future__ import annotations

import asyncio
import os
import signal
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

os.environ.update(
    ENV="test", EVENT_BUS="redis", SANDBOX_BACKEND="local",
    JWT_SECRET="order-refund-browser-acceptance-secret-32-bytes",
    JWT_ACTIVE_KID="order-refund-browser", DATABASE_URL="sqlite+aiosqlite:///:memory:",
    DB_ALLOW_SHARED_FALLBACK="true", ANALYTICS_PG_FALLBACK_ENABLED="true",
    REQUIRE_EMAIL_CODE="false", STRIPE_SHOP_KEY="sk_test_local_no_payment",
)

import fakeredis.aioredis
import httpx
import uvicorn
from httpx import ASGITransport
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from thor_platform.config import settings
from thor_platform.db_base import Base
from thor_platform.db_bindings import LOGICAL_DBS, PLATFORM, TABLE_DB
from thor.domain.models import TenantMember, User
from MAPstore.backend.domain import (  # noqa: F401
    c4_product_model, c5_storefront_models, c6_ugc_models, catalog_models,
    commerce_order_models, d3_inventory_integrity, d4_openapi_models,
    d6_data_transfer, e1_notifications, e2_customers, e3_b2b, e4_apac,
    erp_models, fulfillment_saga_models, order_event_models, support_models,
)
from MAPstore.backend.domain.commerce_order_models import Order, OrderItem, PaymentRefundReceipt, RefundRequest

PORT = 8817
BUYER_EMAIL = "refund-browser-buyer@example.com"
OTHER_EMAIL = "refund-browser-other@example.com"
PASSWORD = "Str0ng!Passw0rd"


async def main() -> None:
    from app import main as platform_main
    from thor_platform import db, redis_client
    from MAPstore.services import shop_common as shop_common_mod
    from MAPstore.services.shop_catalog.main import app as catalog_app
    from MAPstore.services.shop_order.main import app as order_app
    from MAPstore.services.shop_support.main import app as support_app
    from MAPstore.services.shop_erp.main import app as erp_app
    from MAPstore.services.shop_erp import storefront_internal_api

    root = Path(tempfile.mkdtemp(prefix="map-order-refund-browser-"))
    engines = {name: create_async_engine(f"sqlite+aiosqlite:///{root / f'{name}.db'}") for name in LOGICAL_DBS}
    for engine in engines.values():
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
    factories = {name: async_sessionmaker(engine, expire_on_commit=False) for name, engine in engines.items()}
    binds = {mapper.class_: engines[TABLE_DB.get(mapper.local_table.name, PLATFORM)] for mapper in Base.registry.mappers}
    factory = async_sessionmaker(engines[PLATFORM], binds=binds, expire_on_commit=False)
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)

    @asynccontextmanager
    async def session_factory():
        async with factory() as session:
            yield session

    async def get_db():
        async with factory() as session:
            yield session

    for key, value in {"PLATFORM_SERVICE_URL": "http://platform", "CATALOG_SERVICE_URL": "http://shop-catalog", "ORDER_SERVICE_URL": "http://shop-order", "SUPPORT_SERVICE_URL": "http://shop-support", "ERP_SERVICE_URL": "http://shop-erp"}.items():
        setattr(settings, key, value)
    redis_client.get_redis = lambda: redis
    redis_client.redis_client = redis
    db.session_factory = session_factory
    db.SessionLocal = factory
    db.session_maker = lambda name: factories[name]
    db.get_db = get_db
    storefront_internal_api._raw_get_db = get_db
    shop_common_mod._shopid_locks = {}
    apps = {"platform": platform_main.app, "shop-catalog": catalog_app, "shop-order": order_app, "shop-support": support_app, "shop-erp": erp_app}
    real_client = httpx.AsyncClient

    class Mesh(httpx.AsyncBaseTransport):
        def __init__(self): self.transports = {host: ASGITransport(app=app) for host, app in apps.items()}
        async def handle_async_request(self, request):
            transport = self.transports.get(request.url.host)
            if transport is None: raise httpx.ConnectError(f"isolated mesh has no route for {request.url.host}", request=request)
            return await transport.handle_async_request(request)
        async def aclose(self):
            for transport in self.transports.values(): await transport.aclose()

    mesh = Mesh()
    httpx.AsyncClient = lambda *args, **kwargs: real_client(*args, transport=mesh, **kwargs)
    config = uvicorn.Config(platform_main.app, host="127.0.0.1", port=PORT, lifespan="off", log_level="warning")
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    for _ in range(100):
        if server.started: break
        await asyncio.sleep(0.05)
    if not server.started: raise RuntimeError("isolated Order gateway did not start")
    try:
        async with real_client(base_url=f"http://127.0.0.1:{PORT}", trust_env=False) as client:
            users = {}
            for email in (BUYER_EMAIL, OTHER_EMAIL):
                response = await client.post("/v1/auth/register", json={"email": email, "password": PASSWORD, "tenant_name": email.split("@")[0]})
                if response.status_code not in (200, 201, 409): raise RuntimeError(f"registration failed: {response.status_code} {response.text}")
                users[email] = await factory_session_user(factory, email)
            buyer, buyer_tenant_id = users[BUYER_EMAIL]
            async with factory() as session:
                async def add_order(order_no, currency, requested, status="pending", receipt_currency=None, cumulative=0):
                    order = Order(tenant_id=buyer_tenant_id, seller_tenant_id="refund-browser-seller", user_id=buyer.id, order_no=order_no, status="shipped", currency=currency, subtotal_cents=5000, total_cents=5000, payment_provider="stripe", payment_ref=f"local-{order_no}")
                    session.add(order)
                    await session.flush()
                    session.add(OrderItem(tenant_id=buyer_tenant_id, order_id=order.id, product_id=f"product-{order_no}", product_name="Refund browser fixture", unit_price_cents=5000, qty=1))
                    session.add(RefundRequest(tenant_id=buyer_tenant_id, user_id=buyer.id, order_id=order.id, reason="Browser acceptance request", amount_cents=requested, status=status))
                    if receipt_currency:
                        session.add(PaymentRefundReceipt(tenant_id=buyer_tenant_id, provider="stripe", provider_refund_id=f"receipt-{order_no}", order_id=order.id, order_no=order.order_no, payment_ref=order.payment_ref, amount_cents=cumulative, cumulative_refunded_cents=cumulative, currency=receipt_currency, idempotency_key=f"key-{order_no}", source="order_execution"))
                    return order
                no_receipt = await add_order("SHOP-REFUND-BROWSER-NORECEIPT", "USD", 2500, status="approved")
                verified = await add_order("SHOP-REFUND-BROWSER-VERIFIED", "USD", 4000, status="approved", receipt_currency="USD", cumulative=1500)
                mismatch = await add_order("SHOP-REFUND-BROWSER-MISMATCH", "USD", 1000, receipt_currency="EUR", cumulative=999)
                rejected = await add_order("SHOP-REFUND-BROWSER-REJECTED", "USD", 1800, status="rejected")
                await session.commit()
        print(f"READY gateway=http://127.0.0.1:{PORT} buyer={BUYER_EMAIL} other={OTHER_EMAIL} password={PASSWORD} no_receipt={no_receipt.id} verified={verified.id} mismatch={mismatch.id} rejected={rejected.id} sqlite={root}", flush=True)
        stop = asyncio.Event(); loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM): loop.add_signal_handler(sig, stop.set)
        await stop.wait()
    finally:
        server.should_exit = True
        await task
        await mesh.aclose(); await redis.aclose(); httpx.AsyncClient = real_client
        for engine in engines.values(): await engine.dispose()


async def factory_session_user(factory, email):
    async with factory() as session:
        user = await session.scalar(select(User).where(User.email == email))
        if not user: raise RuntimeError(f"missing registered user {email}")
        member = await session.scalar(select(TenantMember).where(TenantMember.user_id == user.id))
        if not member: raise RuntimeError(f"missing tenant membership for {email}")
        return user, member.tenant_id


if __name__ == "__main__": asyncio.run(main())
