"""Self-contained real-service harness for T16 content-to-order attribution.

The harness uses isolated SQLite files plus the production ASGI applications and
service mesh. It seeds only deterministic acceptance facts; no provider charge
or business response is mocked.
"""
from __future__ import annotations

import asyncio
import os
import shutil
import signal
import tempfile
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
os.environ.update(
    ENV="test", EVENT_BUS="redis", SANDBOX_BACKEND="local",
    JWT_SECRET="t16-content-order-attribution-secret-32-bytes",
    JWT_ACTIVE_KID="t16-content-order-attribution", DB_ALLOW_SHARED_FALLBACK="true",
    ANALYTICS_PG_FALLBACK_ENABLED="true", REQUIRE_EMAIL_CODE="false",
    STRIPE_SHOP_KEY="sk_test_t16_no_charge", INTERNAL_API_TOKEN="t16-internal-token",
    PYTHONPATH=f"{ROOT / 'backend'}:{ROOT}",
)

import fakeredis.aioredis
import httpx
import uvicorn
from httpx import ASGITransport
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from thor_platform.config import settings
from thor.domain.models import PLATFORM_TENANT_SLUG, SellerShop, Tenant
from thor_platform import db, redis_client
from thor_platform.db_base import Base
from thor_platform.db_bindings import CATALOG, LOGICAL_DBS, ORDER, PLATFORM, TABLE_DB
from MAPstore.backend.domain import (  # noqa: F401
    c4_product_model, c5_storefront_models, c6_ugc_models, catalog_models,
    commerce_order_models, content_product_models, d3_inventory_integrity,
    d4_openapi_models, d6_data_transfer, e1_notifications, e2_customers,
    e3_b2b, e4_apac, erp_models, fulfillment_saga_models, order_event_models,
    support_models,
)
from MAPstore.backend.domain.catalog_models import Product, ProductVariant
from MAPstore.backend.domain.commerce_order_models import (
    Order, OrderItem, PaymentRefundReceipt,
)
from MAPstore.backend.domain.content_product_models import ShopBlogProductLink
from MAPstore.backend.domain.catalog_models import ShopBlogPost

PORT = int(os.getenv("T16_ATTRIBUTION_GATEWAY_PORT", "8837"))
ORDER_PORT = int(os.getenv("T16_ATTRIBUTION_ORDER_PORT", str(PORT + 1)))
PASSWORD = "Str0ng!Passw0rd"


async def main() -> None:
    from app import main as platform_main
    from thor_platform import db as db_mod
    from MAPstore.services import shop_common as common
    from MAPstore.services.shop_catalog.main import app as catalog_app
    from MAPstore.services.shop_order.main import app as order_app
    from MAPstore.services.shop_erp.main import app as erp_app
    from MAPstore.services.shop_erp import storefront_internal_api

    root = Path(tempfile.mkdtemp(prefix="map-t16-content-order-"))
    engines = {name: create_async_engine(f"sqlite+aiosqlite:///{root / f'{name}.db'}")
               for name in LOGICAL_DBS}
    for engine in engines.values():
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
    factories = {name: async_sessionmaker(engine, expire_on_commit=False)
                 for name, engine in engines.items()}
    binds = {mapper.class_: engines[TABLE_DB.get(mapper.local_table.name, PLATFORM)]
             for mapper in Base.registry.mappers}
    factory = async_sessionmaker(engines[PLATFORM], binds=binds, expire_on_commit=False)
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
        "ERP_SERVICE_URL": "http://shop-erp",
    }.items():
        setattr(settings, key, value)
    settings.CORS_ORIGINS = [
        "http://127.0.0.1:5837", "http://localhost:5837",
        "http://127.0.0.1:5838", "http://localhost:5838",
    ]
    settings.SECURE_COOKIES = False
    redis_client.get_redis = lambda: redis
    redis_client.redis_client = redis
    db_mod.session_factory = session_factory
    db_mod.SessionLocal = factory
    db_mod.session_maker = lambda name: factories[name]
    db_mod.get_db = get_db
    storefront_internal_api._raw_get_db = get_db
    common._shopid_locks = {}

    apps = {
        "platform": platform_main.app, "shop-catalog": catalog_app,
        "shop-order": order_app, "shop-erp": erp_app,
    }
    real_client = httpx.AsyncClient

    class Mesh(httpx.AsyncBaseTransport):
        def __init__(self):
            self.transports = {host: ASGITransport(app=app) for host, app in apps.items()}

        async def handle_async_request(self, request):
            transport = self.transports.get(request.url.host)
            if transport is None:
                raise httpx.ConnectError(f"T16 isolated mesh has no route for {request.url.host}", request=request)
            return await transport.handle_async_request(request)

        async def aclose(self):
            for transport in self.transports.values():
                await transport.aclose()

    mesh = Mesh()

    def mesh_client(*args, **kwargs):
        kwargs.setdefault("transport", mesh)
        return real_client(*args, **kwargs)

    httpx.AsyncClient = mesh_client
    server = uvicorn.Server(uvicorn.Config(
        platform_main.app, host="127.0.0.1", port=PORT, lifespan="off", log_level="warning"))
    order_server = uvicorn.Server(uvicorn.Config(
        order_app, host="127.0.0.1", port=ORDER_PORT, lifespan="off", log_level="warning"))
    task = asyncio.create_task(server.serve())
    order_task = asyncio.create_task(order_server.serve())
    for _ in range(160):
        if server.started and order_server.started:
            break
        await asyncio.sleep(0.05)
    if not server.started or not order_server.started:
        raise RuntimeError("T16 isolated gateway did not start")

    try:
        async with real_client(base_url=f"http://127.0.0.1:{PORT}", trust_env=False) as client:
            async with factories[PLATFORM]() as session:
                session.add(Tenant(id="t16-platform", name="T16 Platform",
                                   slug=PLATFORM_TENANT_SLUG,
                                   commerce_kind="self_operated"))
                await session.commit()

            merchants = {}
            for suffix in ("a", "b"):
                email = f"t16-merchant-{suffix}@example.com"
                response = await client.post("/v1/auth/register", json={
                    "email": email, "password": PASSWORD,
                    "tenant_name": f"T16 Merchant {suffix.upper()}",
                })
                if response.is_error:
                    raise RuntimeError(f"T16 registration failed: {response.status_code} {response.text}")
                tenant_id = response.json()["tenant_id"]
                merchants[suffix] = {"tenant_id": tenant_id, "email": email}
                async with factories[PLATFORM]() as session:
                    session.add(SellerShop(
                        tenant_id=tenant_id,
                        store_name=f"T16 Merchant {suffix.upper()}",
                        store_slug=f"t16-merchant-{suffix}", status="active"))
                    await session.commit()

            now = datetime.utcnow()
            async with factories[CATALOG]() as session:
                for suffix in ("a", "b"):
                    tenant_id = merchants[suffix]["tenant_id"]
                    product_id = f"t16-product-{suffix}"
                    variant_id = f"t16-sku-{suffix}"
                    post_id = f"t16-post-{suffix}"
                    session.add(ShopBlogPost(
                        id=post_id, tenant_id=tenant_id, slug="shared-guide",
                        title=f"T16 shared guide {suffix.upper()}",
                        excerpt="Real editorial source", body="Real journal article",
                        status="published", published_at=now))
                    session.add(Product(
                        id=product_id, tenant_id=tenant_id,
                        name=f"T16 exact product {suffix.upper()}", slug="shared-product",
                        description="Real product from an isolated Catalog API",
                        image_url="", price_cents=2499, currency="USD", stock=10,
                        weight_g=100, active=True, payment_provider="stripe",
                        option_names=["Color"], sale_policy={}))
                    await session.flush()
                    session.add(ProductVariant(
                        id=variant_id, tenant_id=tenant_id, product_id=product_id,
                        sku=f"T16-EXACT-{suffix.upper()}", options={"Color": "Blue"},
                        price_cents=2499, stock=10, active=True))
                    session.add(ShopBlogProductLink(
                        id=f"t16-link-{suffix}", tenant_id=tenant_id, post_id=post_id,
                        merchant_tenant_id=tenant_id, product_id=product_id,
                        variant_id=variant_id))
                await session.commit()

            orders = {}
            async with factories[ORDER]() as session:
                for suffix in ("a", "b"):
                    tenant_id = merchants[suffix]["tenant_id"]
                    product_id = f"t16-product-{suffix}"
                    variant_id = f"t16-sku-{suffix}"
                    source_id = f"journal:{tenant_id}:t16-post-{suffix}"
                    order_id = f"t16-order-{suffix}"
                    status = "pending_payment" if suffix == "a" else "paid"
                    order = Order(
                        id=order_id, tenant_id=f"t16-buyer-{suffix}",
                        seller_tenant_id=tenant_id, user_id=f"t16-buyer-{suffix}",
                        order_no=f"T16-CONFIRM-{suffix.upper()}", status=status,
                        currency="USD", subtotal_cents=2499, total_cents=2499,
                        payment_provider="stripe", payment_ref=("" if suffix == "a" else f"pi_t16_{suffix}"),
                        created_at=now - timedelta(minutes=4),
                        paid_at=(now - timedelta(minutes=3) if suffix == "b" else None),
                        marketing_session_id=f"t16-session-{suffix}",
                        marketing_content_source_id=source_id,
                        checkout_url="https://example.invalid/t16-no-charge")
                    session.add(order)
                    await session.flush()
                    session.add(OrderItem(
                        id=f"t16-item-{suffix}", tenant_id=tenant_id, order_id=order_id,
                        product_id=product_id, product_name=f"T16 exact product {suffix.upper()}",
                        unit_price_cents=2499, qty=1, variant_id=variant_id,
                        variant_sku=f"T16-EXACT-{suffix.upper()}"))
                    orders[suffix] = order
                await session.flush()
                b = orders["b"]
                session.add(PaymentRefundReceipt(
                    tenant_id=merchants["b"]["tenant_id"], provider="stripe",
                    provider_refund_id="re_t16_b", order_id=b.id, order_no=b.order_no,
                    payment_ref="pi_t16_b", amount_cents=500,
                    cumulative_refunded_cents=500, currency="USD",
                    idempotency_key="t16-refund-b", provider_verified_at=now,
                    status="succeeded"))
                await session.commit()

        print(
            "READY gateway=http://127.0.0.1:{port} "
            "order=http://127.0.0.1:{order_port} "
            "shop_a=t16-merchant-a shop_b=t16-merchant-b "
            "order_a=T16-CONFIRM-A order_b=T16-CONFIRM-B "
            "internal_token={token} "
            "merchant_a_email={email_a} merchant_b_email={email_b} "
            "password={password} sqlite={root}".format(
                port=PORT, order_port=ORDER_PORT, token=settings.INTERNAL_TOKEN,
                email_a=merchants["a"]["email"], email_b=merchants["b"]["email"],
                password=PASSWORD, root=root), flush=True)
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, stop.set)
        await stop.wait()
    finally:
        server.should_exit = True
        order_server.should_exit = True
        await task
        await order_task
        await mesh.aclose()
        await redis.aclose()
        httpx.AsyncClient = real_client
        for engine in engines.values():
            await engine.dispose()
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())
