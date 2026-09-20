"""Self-contained real Catalog/Shopfront fixture for T06 browser acceptance.

The fixture uses isolated SQLite databases and the real Platform, Catalog,
Order, Support, and ERP ASGI applications. Browser requests still traverse
the public gateway and service RPC mesh; this file only creates deterministic
merchant/catalog facts before the servers start.
"""
from __future__ import annotations

import asyncio
import os
import signal
import sys
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[5]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT)]
os.environ.update(
    ENV="test", EVENT_BUS="redis", SANDBOX_BACKEND="local",
    JWT_SECRET="t06-product-offer-browser-acceptance-secret-32-bytes",
    JWT_ACTIVE_KID="t06-product-offer-browser", DB_ALLOW_SHARED_FALLBACK="true",
    ANALYTICS_PG_FALLBACK_ENABLED="true", REQUIRE_EMAIL_CODE="false",
    STRIPE_SHOP_KEY="sk_test_local_no_payment", INTERNAL_API_TOKEN="t06-internal-token",
    PYTHONPATH=f"{ROOT / 'backend'}:{ROOT}",
)

import fakeredis.aioredis
import httpx
import uvicorn
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from httpx import ASGITransport

from thor_platform.config import settings
from thor_platform.db_base import Base
from thor_platform.db_bindings import CATALOG, LOGICAL_DBS, ORDER, PLATFORM, TABLE_DB
from thor_platform import db, redis_client
from thor.domain.models import SellerShop, Tenant
from MAPstore.backend.domain import (
    c4_product_model, c5_storefront_models, c6_ugc_models, catalog_models,
    commerce_order_models, d3_inventory_integrity, d4_openapi_models,
    d6_data_transfer, e1_notifications, e2_customers, e3_b2b, e4_apac,
    erp_models, fulfillment_saga_models, order_event_models, support_models,
)
from MAPstore.backend.domain.catalog_models import (
    MarketplaceOffer, MarketplaceProduct, Product, ProductVariant,
)
from MAPstore.backend.domain.commerce_order_models import ShippingZone
from MAPstore.services.shop_catalog.offers_api import identity_digest, identity_facts

GATEWAY_PORT = int(os.getenv("SHOPFRONT_T06_GATEWAY_PORT", "8826"))


async def main() -> None:
    from app import main as platform_main
    from MAPstore.services import shop_common as shop_common_mod
    from MAPstore.services.shop_catalog.main import app as catalog_app
    from MAPstore.services.shop_order.main import app as order_app
    from MAPstore.services.shop_support.main import app as support_app
    from MAPstore.services.shop_erp.main import app as erp_app
    from MAPstore.services.shop_erp import storefront_internal_api

    root = Path(tempfile.mkdtemp(prefix="map-t06-product-offer-"))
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

    for key, value in {
        "PLATFORM_SERVICE_URL": "http://platform",
        "CATALOG_SERVICE_URL": "http://shop-catalog",
        "ORDER_SERVICE_URL": "http://shop-order",
        "SUPPORT_SERVICE_URL": "http://shop-support",
        "ERP_SERVICE_URL": "http://shop-erp",
    }.items():
        setattr(settings, key, value)
    redis_client.get_redis = lambda: redis
    redis_client.redis_client = redis
    db.session_factory = session_factory
    db.SessionLocal = factory
    db.session_maker = lambda name: factories[name]
    db.get_db = get_db
    storefront_internal_api._raw_get_db = get_db
    shop_common_mod._shopid_locks = {}

    async with factories[PLATFORM]() as session:
        platform = Tenant(id="t06-platform", name="T06 Platform", slug="platform", commerce_kind="self_operated")
        session.add(platform)
        session.add_all([
            SellerShop(id="t06-shop-row-a", tenant_id="t06-merchant-a", store_name="T06 Merchant Alpha", store_slug="t06-merchant-alpha", status="active"),
            SellerShop(id="t06-shop-row-b", tenant_id="t06-merchant-b", store_name="T06 Merchant Beta", store_slug="t06-merchant-beta", status="active"),
        ])
        session.add_all([
            Tenant(id="t06-merchant-a", name="T06 Merchant Alpha", slug="t06-merchant-a", commerce_kind="merchant"),
            Tenant(id="t06-merchant-b", name="T06 Merchant Beta", slug="t06-merchant-b", commerce_kind="merchant"),
        ])
        await session.commit()

    async with factories[CATALOG]() as session:
        master = MarketplaceProduct(id="t06-master", tenant_id="t06-platform", title="T06 Exact Cross-Merchant Item", specification="Color Red, exact SKU offer", created_by="t06-curator")
        session.add(master)
        products = [
            ("t06-product-a", "t06-merchant-a", "t06-alpha-item", "t06-variant-a", "T06-ALPHA-RED", 1999),
            ("t06-product-b", "t06-merchant-b", "t06-beta-item", "t06-variant-b", "T06-BETA-RED", 2199),
        ]
        for product_id, tenant_id, slug, variant_id, sku, price in products:
            product = Product(
                id=product_id, tenant_id=tenant_id, name="T06 Exact Cross-Merchant Item",
                slug=slug, description="Deterministic T06 acceptance product.", image_url="",
                price_cents=price, currency="USD", stock=0, weight_g=400,
                option_names=["Color"], category_id="t06-category", active=True,
                payment_provider="stripe", product_kind="simple", sale_policy={},
            )
            variant = ProductVariant(
                id=variant_id, tenant_id=tenant_id, product_id=product_id,
                sku=sku, options={"Color": "Red"}, price_cents=price,
                stock=10, weight_g=400, active=True,
            )
            session.add_all([product, variant])
        session.add(Product(
            id="t06-no-seller", tenant_id="t06-platform", name="T06 No Seller Context",
            slug="t06-no-seller", description="Product used to assert fail-closed seller display.",
            image_url="", price_cents=1500, currency="USD", stock=10, weight_g=200,
            category_id="t06-category", active=True, payment_provider="stripe",
            product_kind="simple", sale_policy={},
        ))
        await session.flush()
        for product_id, tenant_id, _, variant_id, _, _ in products:
            product = await session.get(Product, product_id)
            variant = await session.get(ProductVariant, variant_id)
            facts = await identity_facts(session, product, variant)
            session.add(MarketplaceOffer(
                id=f"t06-offer-{tenant_id[-1]}", tenant_id="t06-platform", catalog_product_id=master.id,
                seller_tenant_id=tenant_id, product_id=product_id, variant_id=variant_id,
                condition="new", identity_hash=identity_digest(facts), source_snapshot=facts,
                active=True, reviewed_by="t06-curator",
            ))
        await session.commit()

    async with factories[ORDER]() as session:
        session.add_all([
            ShippingZone(id="t06-zone-a", tenant_id="t06-merchant-a", name="T06 Alpha US", countries=["US"], base_fee_cents=499, currency="USD", handling_business_days=1, transit_min_business_days=3, transit_max_business_days=7),
            ShippingZone(id="t06-zone-b", tenant_id="t06-merchant-b", name="T06 Beta US", countries=["US"], base_fee_cents=599, currency="USD", handling_business_days=1, transit_min_business_days=4, transit_max_business_days=8),
        ])
        await session.commit()

    apps = {"platform": platform_main.app, "shop-catalog": catalog_app, "shop-order": order_app, "shop-support": support_app, "shop-erp": erp_app}
    real_client = httpx.AsyncClient

    class Mesh(httpx.AsyncBaseTransport):
        def __init__(self):
            self.transports = {host: ASGITransport(app=app) for host, app in apps.items()}

        async def handle_async_request(self, request):
            transport = self.transports.get(request.url.host)
            if transport is None:
                raise httpx.ConnectError(f"T06 isolated mesh has no route for {request.url.host}", request=request)
            return await transport.handle_async_request(request)

        async def aclose(self):
            for transport in self.transports.values():
                await transport.aclose()

    mesh = Mesh()
    httpx.AsyncClient = lambda *args, **kwargs: real_client(*args, transport=mesh, **kwargs)
    config = uvicorn.Config(platform_main.app, host="127.0.0.1", port=GATEWAY_PORT, lifespan="off", log_level="warning")
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    for _ in range(120):
        if server.started:
            break
        await asyncio.sleep(0.05)
    if not server.started:
        raise RuntimeError("T06 isolated gateway did not start")
    try:
        print(
            "READY "
            f"gateway=http://127.0.0.1:{GATEWAY_PORT} "
            "product_a=t06-product-a shop_a=t06-merchant-alpha "
            "product_b=t06-product-b shop_b=t06-merchant-beta "
            "no_seller=t06-no-seller sqlite=" + str(root),
            flush=True,
        )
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
        httpx.AsyncClient = real_client
        for engine in engines.values():
            await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
