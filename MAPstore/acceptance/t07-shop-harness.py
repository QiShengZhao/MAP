"""Self-contained T07 merchant storefront fixture.

Only deterministic facts are seeded: three real seller shops, one published
CMS release, one category and one product for shop A. Browser requests still
use the real Platform, Catalog, ERP and Shopfront ASGI routes over isolated
SQLite databases. FAIL_CATEGORY_ONCE injects one transport outage so the
retry assertion can recover through the real Catalog app.
"""
from __future__ import annotations

import asyncio
import os
import signal
import sys
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT)]
os.environ.update(
    ENV="test", EVENT_BUS="redis", SANDBOX_BACKEND="local",
    JWT_SECRET="t07-shop-browser-acceptance-secret-32-bytes",
    JWT_ACTIVE_KID="t07-shop-browser", DB_ALLOW_SHARED_FALLBACK="true",
    ANALYTICS_PG_FALLBACK_ENABLED="true", REQUIRE_EMAIL_CODE="false",
    STRIPE_SHOP_KEY="sk_test_local_no_payment", INTERNAL_API_TOKEN="t07-internal-token",
    PYTHONPATH=f"{ROOT / 'backend'}:{ROOT}",
)

import fakeredis.aioredis
import httpx
import uvicorn
from httpx import ASGITransport
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from thor_platform.config import settings
from thor_platform.db_base import Base
from thor_platform.db_bindings import CATALOG, LOGICAL_DBS, PLATFORM, TABLE_DB
from thor_platform import db, redis_client
from thor.domain.models import SellerShop, Tenant
from MAPstore.backend.domain import (
    c4_product_model, c5_storefront_models, c6_ugc_models, catalog_models,
    commerce_order_models, d3_inventory_integrity, d4_openapi_models,
    d6_data_transfer, e1_notifications, e2_customers, e3_b2b, e4_apac,
    erp_models, fulfillment_saga_models, order_event_models, support_models,
)
from MAPstore.backend.domain.catalog_models import Product, ShopCategory
from MAPstore.backend.domain.erp_models import ErpWebsitePage, ErpWebsiteSite
from MAPstore.backend.domain.c5_storefront_models import ErpStorefrontPageRelease

GATEWAY_PORT = int(os.getenv("SHOPFRONT_T07_GATEWAY_PORT", "8837"))


async def main() -> None:
    from app import main as platform_main
    from MAPstore.services import shop_common as shop_common_mod
    from MAPstore.services.shop_catalog.main import app as catalog_app
    from MAPstore.services.shop_order.main import app as order_app
    from MAPstore.services.shop_support.main import app as support_app
    from MAPstore.services.shop_erp.main import app as erp_app
    from MAPstore.services.shop_erp import storefront_internal_api

    root = Path(tempfile.mkdtemp(prefix="map-t07-shop-"))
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
        session.add(Tenant(id="t07-platform", name="T07 Platform", slug="platform", commerce_kind="self_operated"))
        session.add_all([
            Tenant(id="t07-merchant-a", name="T07 Atlas Goods", slug="t07-merchant-a", commerce_kind="merchant"),
            Tenant(id="t07-merchant-b", name="T07 Empty House", slug="t07-merchant-b", commerce_kind="merchant"),
            Tenant(id="t07-merchant-c", name="T07 Closed House", slug="t07-merchant-c", commerce_kind="merchant"),
        ])
        session.add_all([
            SellerShop(id="t07-shop-a", tenant_id="t07-merchant-a", store_name="T07 Atlas Goods", store_slug="t07-atlas", description="Published merchant storefront A", status="active"),
            SellerShop(id="t07-shop-b", tenant_id="t07-merchant-b", store_name="T07 Empty House", store_slug="t07-empty", description="", status="active"),
            SellerShop(id="t07-shop-c", tenant_id="t07-merchant-c", store_name="T07 Closed House", store_slug="t07-closed", description="Should never be public", status="suspended"),
        ])
        await session.commit()

    async with factories[CATALOG]() as session:
        category = ShopCategory(id="t07-category-a", tenant_id="t07-merchant-a", slug="field-notes", name="Field Notes", names={"en": "Field Notes"}, description="Real A category", parent_id="", sort_order=1, active=True)
        session.add(category)
        session.add(Product(
            id="t07-product-a", tenant_id="t07-merchant-a", name="Atlas Field Journal",
            slug="atlas-field-journal", description="Real A catalog product", image_url="",
            price_cents=2400, currency="USD", stock=12, weight_g=250,
            category_id=category.id, active=True, payment_provider="stripe",
            product_kind="simple", sale_policy={},
        ))
        site = ErpWebsiteSite(id="t07-site-a", tenant_id="t07-merchant-a", code="main", name="Atlas Goods", status="published", is_default=True, default_locale="en", locales=["en", "ar"], currencies=["USD"], timezone="UTC")
        session.add(site)
        home = ErpWebsitePage(id="t07-page-home", tenant_id="t07-merchant-a", site_id=site.id, slug="home", title="Atlas Goods", page_type="home", status="published", storefront_published_revision=1, storefront_release_counter=1)
        returns = ErpWebsitePage(id="t07-page-returns", tenant_id="t07-merchant-a", site_id=site.id, slug="returns", title="Atlas Returns", page_type="terms", status="published", storefront_published_revision=1, storefront_release_counter=1)
        session.add_all([home, returns])
        session.add_all([
            ErpStorefrontPageRelease(id="t07-release-home", tenant_id="t07-merchant-a", page_id=home.id, release_revision=1, source_draft_revision=1, schema_version=1, template="product_grid", modules=[
                {"id": "t07-about", "type": "about", "config": {"title": "About Atlas Goods", "text": "Published merchant story from CMS."}, "visibility": {"enabled": True, "countries": []}},
                {"id": "t07-info", "type": "policy_links", "config": {"title": "Store information", "contact_url": "/contact?shop=t07-atlas", "policy_url": "/shop/t07-atlas/policy/returns"}, "visibility": {"enabled": True, "countries": []}},
            ], kind="publish", published_by="t07-erp"),
            ErpStorefrontPageRelease(id="t07-release-returns", tenant_id="t07-merchant-a", page_id=returns.id, release_revision=1, source_draft_revision=1, schema_version=1, template="rich_text", modules=[
                {"id": "t07-returns-text", "type": "rich_text", "config": {"title": "Returns", "text": "Published Atlas return terms."}, "visibility": {"enabled": True, "countries": []}},
            ], kind="publish", published_by="t07-erp"),
        ])
        await session.commit()

    apps = {"platform": platform_main.app, "shop-catalog": catalog_app, "shop-order": order_app, "shop-support": support_app, "shop-erp": erp_app}
    real_client = httpx.AsyncClient
    fail_category_once = os.getenv("SHOPFRONT_T07_FAIL_CATEGORY_ONCE", "1") == "1"

    class Mesh(httpx.AsyncBaseTransport):
        def __init__(self):
            self.transports = {host: ASGITransport(app=app) for host, app in apps.items()}
            self.failed = False

        async def handle_async_request(self, request):
            if fail_category_once and not self.failed and request.url.host == "shop-catalog" and request.url.path == "/v1/shop/categories":
                self.failed = True
                return httpx.Response(503, request=request, json={"detail": "T07 injected catalog transport outage; retry reaches real Catalog"})
            transport = self.transports.get(request.url.host)
            if transport is None:
                raise httpx.ConnectError(f"T07 isolated mesh has no route for {request.url.host}", request=request)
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
        raise RuntimeError("T07 isolated gateway did not start")
    try:
        print(f"READY gateway=http://127.0.0.1:{GATEWAY_PORT} shop_a=t07-atlas shop_b=t07-empty shop_c=t07-closed category=t07-category-a sqlite={root} fail_category_once={fail_category_once}", flush=True)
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
