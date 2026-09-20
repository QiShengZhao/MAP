"""Isolated real Catalog/Order services for the complete T06 buyer path."""
from __future__ import annotations
import asyncio, os, shutil, signal, sys, tempfile
from datetime import datetime
import socket
from contextlib import asynccontextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[5]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT)]
os.environ.update(ENV="test", EVENT_BUS="redis", SANDBOX_BACKEND="local",
    JWT_SECRET="t06-complete-vertical-secret-32-bytes", JWT_ACTIVE_KID="t06-complete-vertical",
    DB_ALLOW_SHARED_FALLBACK="true", ANALYTICS_PG_FALLBACK_ENABLED="true",
    REQUIRE_EMAIL_CODE="false", STRIPE_SHOP_KEY="sk_test_t06_no_payment",
    INTERNAL_API_TOKEN="t06-vertical-token", PYTHONPATH=f"{ROOT / 'backend'}:{ROOT}")

import fakeredis.aioredis
import httpx, uvicorn
from httpx import ASGITransport
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from thor_platform.config import settings
from thor.domain.models import SellerShop, Tenant
from thor_platform import db, redis_client
from thor_platform.db_base import Base
from thor_platform.db_bindings import CATALOG, ERP, LOGICAL_DBS, ORDER, PLATFORM, TABLE_DB
from MAPstore.backend.domain import (c4_product_model, c5_storefront_models, c6_ugc_models,
    catalog_models, commerce_order_models, d3_inventory_integrity, d4_openapi_models,
    d6_data_transfer, e1_notifications, e2_customers, e3_b2b, e4_apac, erp_models,
    fulfillment_saga_models, order_event_models, support_models)
from MAPstore.backend.domain.c5_storefront_models import ErpStorefrontPageRelease
from MAPstore.backend.domain.catalog_models import Product, ProductVariant, ShopCategory
from MAPstore.backend.domain.commerce_order_models import ShippingZone
from MAPstore.backend.domain.erp_models import ErpWebsitePage, ErpWebsiteSite
from MAPstore.services.shop_erp.storefront_publishing import validate_layout

def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])

PORT = int(os.getenv("SHOPFRONT_T06_VERTICAL_GATEWAY_PORT") or free_port())
SHOPFRONT_PORT = int(os.getenv("SHOPFRONT_T06_VERTICAL_SHOPFRONT_PORT") or "0")

async def main() -> None:
    from app import main as platform_main
    from MAPstore.services import shop_common as common
    from MAPstore.services.shop_catalog.main import app as catalog_app
    from MAPstore.services.shop_order.main import app as order_app
    from MAPstore.services.shop_support.main import app as support_app
    from MAPstore.services.shop_erp.main import app as erp_app
    from MAPstore.services.shop_erp import storefront_internal_api

    root = Path(tempfile.mkdtemp(prefix="map-t06-complete-vertical-"))
    engines = {name: create_async_engine(f"sqlite+aiosqlite:///{root / f'{name}.db'}") for name in LOGICAL_DBS}
    for engine in engines.values():
        async with engine.begin() as connection: await connection.run_sync(Base.metadata.create_all)
    factories = {name: async_sessionmaker(engine, expire_on_commit=False) for name, engine in engines.items()}
    binds = {m.class_: engines[TABLE_DB.get(m.local_table.name, PLATFORM)] for m in Base.registry.mappers}
    factory = async_sessionmaker(engines[PLATFORM], binds=binds, expire_on_commit=False)
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    @asynccontextmanager
    async def session_factory():
        async with factory() as session: yield session
    async def get_db():
        async with factory() as session: yield session
    for key, value in {"PLATFORM_SERVICE_URL":"http://platform", "CATALOG_SERVICE_URL":"http://shop-catalog",
                       "ORDER_SERVICE_URL":"http://shop-order", "SUPPORT_SERVICE_URL":"http://shop-support",
                       "ERP_SERVICE_URL":"http://shop-erp"}.items(): setattr(settings, key, value)
    settings.CORS_ORIGINS = [origin for origin in [f"http://127.0.0.1:{SHOPFRONT_PORT}", f"http://localhost:{SHOPFRONT_PORT}"] if SHOPFRONT_PORT]
    settings.SECURE_COOKIES = False
    redis_client.get_redis = lambda: redis; redis_client.redis_client = redis
    db.session_factory = session_factory; db.SessionLocal = factory; db.session_maker = lambda name: factories[name]
    db.get_db = get_db; storefront_internal_api._raw_get_db = get_db; common._shopid_locks = {}

    async with factories[PLATFORM]() as session:
        session.add_all([
            Tenant(id="t06v-platform", name="T06V Platform", slug="platform", commerce_kind="self_operated"),
            Tenant(id="t06v-merchant-a", name="T06V Merchant Alpha", slug="t06v-merchant-a", commerce_kind="merchant"),
            Tenant(id="t06v-merchant-b", name="T06V Merchant Beta", slug="t06v-merchant-b", commerce_kind="merchant"),
            SellerShop(id="t06v-shop-a", tenant_id="t06v-merchant-a", store_name="T06V Merchant Alpha", store_slug="t06v-alpha", status="active"),
            SellerShop(id="t06v-shop-b", tenant_id="t06v-merchant-b", store_name="T06V Merchant Beta", store_slug="t06v-beta", status="active"),
        ])
        await session.commit()
    title = "T06 Professional Precision Travel Workstation Accessory Set With Extra Long Product Name"
    async with factories[CATALOG]() as session:
        session.add_all([
            ShopCategory(id="t06v-vertical-precision-tools", tenant_id="t06v-platform", name="Precision Tools", slug="precision-tools", active=True),
            ShopCategory(id="t06v-vertical-empty-tools", tenant_id="t06v-platform", name="Empty Tools", slug="empty-tools", active=True),
            Product(id="t06v-long-product", tenant_id="t06v-merchant-a", name=title, slug="t06v-long-product",
                    description="Real isolated T06 product with two selectable SKUs.", image_url="", price_cents=1999,
                    currency="USD", stock=0, weight_g=400, option_names=["Color"], category_id="t06v-vertical-precision-tools",
                    active=True, payment_provider="stripe", product_kind="simple", sale_policy={}),
            Product(id="t06v-beta-product", tenant_id="t06v-merchant-b", name="T06V Beta Merchant Travel Accessory",
                    slug="t06v-beta-product", description="Second merchant product for isolation checks.", image_url="/store/products/catalog/electronics.png",
                    price_cents=2199, currency="USD", stock=4, weight_g=300, category_id="t06v-vertical-precision-tools",
                    active=True, payment_provider="stripe", product_kind="simple", sale_policy={}),
        ])
        await session.flush()
        session.add_all([
            ProductVariant(id="t06v-red", tenant_id="t06v-merchant-a", product_id="t06v-long-product", sku="T06V-RED-EXACT", options={"Color":"Red"}, price_cents=1999, stock=7, weight_g=400, active=True),
            ProductVariant(id="t06v-blue", tenant_id="t06v-merchant-a", product_id="t06v-long-product", sku="T06V-BLUE-EXACT", options={"Color":"Blue"}, price_cents=2099, stock=5, weight_g=400, active=True),
        ])
        await session.commit()
    async with factories[ORDER]() as session:
        session.add_all([
            ShippingZone(id="t06v-zone-a", tenant_id="t06v-merchant-a", name="T06V Alpha US", countries=["US"], base_fee_cents=499, currency="USD", handling_business_days=1, transit_min_business_days=3, transit_max_business_days=7),
            ShippingZone(id="t06v-zone-b", tenant_id="t06v-merchant-b", name="T06V Beta US", countries=["US"], base_fee_cents=599, currency="USD", handling_business_days=1, transit_min_business_days=4, transit_max_business_days=8),
        ])
        await session.commit()

    storefront_modules = validate_layout(
        schema_version=1,
        template="product_grid",
        context="merchant",
        modules=[
            {
                "id": "t06-alpha-hero",
                "type": "hero",
                "config": {
                    "title": "T06 Merchant Alpha",
                    "subtitle": "Published isolated storefront",
                },
                "visibility": {"enabled": True, "countries": []},
            },
            {
                "id": "t06-alpha-collection",
                "type": "collection",
                "config": {
                    "title": "Precision Tools",
                    "category_id": "t06v-vertical-precision-tools",
                    "limit": 8,
                },
                "visibility": {"enabled": True, "countries": []},
            },
        ],
    )
    async with factories[ERP]() as session:
        site = ErpWebsiteSite(
            id="t06-site-alpha",
            tenant_id="t06v-merchant-a",
            code="main",
            name="T06 Merchant Alpha",
            status="published",
            is_default=True,
            default_locale="en",
            locales=["en", "ar"],
            currencies=["USD"],
            timezone="UTC",
        )
        page = ErpWebsitePage(
            id="t06-page-alpha",
            tenant_id="t06v-merchant-a",
            site_id=site.id,
            slug="t06v-alpha",
            title="T06 Merchant Alpha",
            page_type="home",
            status="published",
            published_at=datetime.utcnow(),
            storefront_draft_revision=1,
            storefront_published_revision=1,
            storefront_release_counter=1,
        )
        release = ErpStorefrontPageRelease(
            id="t06-release-alpha",
            tenant_id="t06v-merchant-a",
            page_id=page.id,
            release_revision=1,
            source_draft_revision=1,
            source_release_revision=1,
            schema_version=1,
            template="product_grid",
            modules=storefront_modules,
            kind="publish",
            published_by="t06-erp",
        )
        session.add_all([site, page, release])
        await session.commit()
    apps = {"platform":platform_main.app, "shop-catalog":catalog_app, "shop-order":order_app, "shop-support":support_app, "shop-erp":erp_app}
    real_client = httpx.AsyncClient
    class Mesh(httpx.AsyncBaseTransport):
        def __init__(self): self.transports = {host: ASGITransport(app=app) for host, app in apps.items()}
        async def handle_async_request(self, request):
            transport = self.transports.get(request.url.host)
            if transport is None: raise httpx.ConnectError(f"T06 isolated mesh has no route for {request.url.host}", request=request)
            return await transport.handle_async_request(request)
        async def aclose(self):
            for transport in self.transports.values(): await transport.aclose()
    mesh = Mesh(); httpx.AsyncClient = lambda *args, **kwargs: real_client(*args, transport=mesh, **kwargs)
    server = uvicorn.Server(uvicorn.Config(platform_main.app, host="127.0.0.1", port=PORT, lifespan="off", log_level="warning"))
    task = asyncio.create_task(server.serve())
    for _ in range(120):
        if server.started: break
        await asyncio.sleep(0.05)
    if not server.started: raise RuntimeError("T06 complete vertical gateway did not start")
    try:
        print(f"READY gateway=http://127.0.0.1:{PORT} shop_a=t06v-alpha shop_b=t06v-beta product=t06v-long-product red=t06v-red blue=t06v-blue category=precision-tools empty_category=empty-tools sqlite={root}", flush=True)
        stop = asyncio.Event(); loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM): loop.add_signal_handler(sig, stop.set)
        await stop.wait()
    finally:
        server.should_exit = True; await task; await mesh.aclose(); await redis.aclose(); httpx.AsyncClient = real_client
        for engine in engines.values(): await engine.dispose()
        shutil.rmtree(root, ignore_errors=True)
if __name__ == "__main__": asyncio.run(main())
