"""Isolated, browser-facing merchant behavior acceptance harness.

Run from the repository root. It creates per-service temporary SQLite files,
uses the real ASGI applications and service-mesh transport, then serves the
main application at http://127.0.0.1:8197. No production service or database
is contacted. Stop with Ctrl-C to remove the temporary database directory.
"""
from __future__ import annotations

import asyncio
import os
import signal
import tempfile
import shutil
from contextlib import asynccontextmanager
from pathlib import Path

os.environ.update(
    ENV="test", EVENT_BUS="redis", SANDBOX_BACKEND="local",
    JWT_SECRET="storefront-local-acceptance-secret-32-bytes",
    JWT_ACTIVE_KID="local-acceptance", DATABASE_URL="sqlite+aiosqlite:///:memory:",
    DB_ALLOW_SHARED_FALLBACK="true", ANALYTICS_PG_FALLBACK_ENABLED="true",
    REQUIRE_EMAIL_CODE="false", STRIPE_SHOP_KEY="sk_test_local_acceptance",
)

import fakeredis.aioredis
import httpx
import uvicorn
from httpx import ASGITransport
from sqlalchemy import select
from starlette.responses import JSONResponse
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from thor_platform.config import settings
from thor_platform.db_base import Base
from thor_platform.db_bindings import LOGICAL_DBS, PLATFORM, TABLE_DB
from MAPstore.backend.domain import (  # noqa: F401
    c4_product_model, c5_storefront_models, c6_ugc_models, catalog_models,
    commerce_order_models, d3_inventory_integrity, d4_openapi_models,
    d6_data_transfer, e1_notifications, e2_customers, e3_b2b, e4_apac,
    erp_models, fulfillment_saga_models, order_event_models, support_models,
)
from thor.domain.models import SellerShop, Tenant, PLATFORM_TENANT_SLUG
from thor_platform.db_bindings import CATALOG
from MAPstore.backend.domain.catalog_models import PlatformContent, Product, ShopCategory
from MAPstore.backend.domain.c5_storefront_models import ErpStorefrontPageRelease
from MAPstore.backend.domain.erp_models import ErpWebsitePage, ErpWebsiteSite
from MAPstore.services.shop_erp import storefront_publishing


PORT = 8898
EMAIL = "storefront-merchant@example.com"
PASSWORD = "Str0ng!Passw0rd"


async def main() -> None:
    settings.CORS_ORIGINS = ["http://127.0.0.1:5599"]
    settings.SECURE_COOKIES = False  # Disposable loopback-only browser fixture.
    from app import main as platform_main
    from thor_platform import db, redis_client
    from MAPstore.services import shop_common as shop_common_mod
    from MAPstore.services.shop_catalog.main import app as catalog_app
    from MAPstore.services.shop_order.main import app as order_app
    from MAPstore.services.shop_support.main import app as support_app
    from MAPstore.services.shop_erp.main import app as erp_app
    from agent.main import app as agent_app
    from MAPstore.services.shop_erp import storefront_internal_api

    existing_root = None  # Disposable real-model fixtures, never production inventory.
    root = Path(existing_root) if existing_root else Path(tempfile.mkdtemp(prefix="map-t07-shop-acceptance-"))
    category_failures = {"t07-a": 1}

    @catalog_app.middleware("http")
    async def t07_category_failure(request, call_next):
        if request.method == "GET" and request.url.path == "/v1/shop/categories":
            shop = request.query_params.get("shop", "")
            if category_failures.get(shop, 0) > 0:
                category_failures[shop] -= 1
                return JSONResponse({"detail": "T07 controlled Catalog category failure"}, status_code=502)
        return await call_next(request)
    if existing_root and not root.is_dir():
        raise RuntimeError(f"MAP_STOREFRONT_ACCEPTANCE_DIR does not exist: {root}")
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
        "PLATFORM_SERVICE_URL": "http://platform", "CATALOG_SERVICE_URL": "http://shop-catalog",
        "ORDER_SERVICE_URL": "http://shop-order", "SUPPORT_SERVICE_URL": "http://shop-support",
        "ERP_SERVICE_URL": "http://shop-erp", "AGENT_SERVICE_URL": "http://agent",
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

    service_apps = {
        "platform": platform_main.app, "shop-catalog": catalog_app, "shop-order": order_app,
        "shop-support": support_app, "shop-erp": erp_app, "agent": agent_app,
    }
    real_async_client = httpx.AsyncClient

    class ServiceMesh(httpx.AsyncBaseTransport):
        def __init__(self):
            self.transports = {host: ASGITransport(app=app) for host, app in service_apps.items()}

        async def handle_async_request(self, request):
            transport = self.transports.get(request.url.host)
            if transport is None:
                raise httpx.ConnectError(f"isolated mesh has no route for {request.url.host}", request=request)
            return await transport.handle_async_request(request)

        async def aclose(self):
            for transport in self.transports.values():
                await transport.aclose()

    mesh = ServiceMesh()

    def mesh_client(*args, **kwargs):
        kwargs.setdefault("transport", mesh)
        return real_async_client(*args, **kwargs)

    httpx.AsyncClient = mesh_client
    config = uvicorn.Config(platform_main.app, host="127.0.0.1", port=PORT, lifespan="off", log_level="warning")
    server = uvicorn.Server(config)
    server_task = asyncio.create_task(server.serve())
    for _ in range(100):
        if server.started:
            break
        await asyncio.sleep(0.05)
    if not server.started:
        raise RuntimeError("local ASGI listener did not start")

    try:
        async with real_async_client(base_url=f"http://127.0.0.1:{PORT}", trust_env=False) as client:
            if not existing_root:
                async with factories[PLATFORM]() as session:
                    session.add(Tenant(name="TEST platform", slug=PLATFORM_TENANT_SLUG, commerce_kind="self_operated"))
                    await session.commit()
                tenant_ids = {}
                for suffix, slug in (("a", "t07-a"), ("b", "t07-b"), ("c", "t07-c")):
                    registration = await client.post("/v1/auth/register", json={"email": f"t07-{suffix}@example.com", "password": PASSWORD, "tenant_name": f"T07 merchant {suffix}"})
                    if registration.is_error:
                        raise RuntimeError(f"local registration failed: {registration.status_code}")
                    tenant_id = registration.json()["tenant_id"]
                    tenant_ids[suffix] = tenant_id
                    async with factory() as session:
                        session.add(SellerShop(tenant_id=tenant_id, store_name=f"T07 merchant {suffix}", store_slug=slug,
                                               status="suspended" if suffix == "c" else "active"))
                        await session.commit()
                    if suffix in {"a", "b", "c"}:
                        async with factories[CATALOG]() as session:
                            for index in range(1, 5):
                                session.add(Product(id=f"test-t07-{suffix}-product-{index}", tenant_id=tenant_id,
                                    slug=f"test-t07-{suffix}-product-{index}", name=f"TEST behavior {suffix.upper()} product {index}",
                                    description="Isolated behavior acceptance fixture; not commercial inventory.",
                                    price_cents=1000 + index, currency="USD", stock=5,
                                    category_id="t07-a-category" if suffix == "a" else None,
                                    active=(suffix == "a")))
                            if suffix == "a":
                                session.add(Product(id="test-behavior-a-inactive", tenant_id=tenant_id,
                                    slug="test-behavior-a-inactive", name="TEST behavior inactive product",
                                    description="Isolated inactive behavior fixture; not commercial inventory.",
                                    price_cents=1999, currency="USD", stock=0, active=False))
                            await session.commit()
                async with factories[PLATFORM]() as session:
                    platform_id = (await session.scalar(select(Tenant).where(Tenant.slug == PLATFORM_TENANT_SLUG))).id
                async with factories[CATALOG]() as session:
                    session.add(ShopCategory(id="t07-a-category", tenant_id=tenant_ids["a"], slug="essentials", name="T07 Essentials", sort_order=1, active=True))
                    for index, (handle, title, body) in enumerate([
                        ("about", "T07 About", "Published T07 about content."),
                        ("policy", "T07 Policy", "Published T07 policy content."),
                        ("contact", "T07 Contact", "Published T07 contact content."),
                    ], 1):
                        session.add(PlatformContent(tenant_id=platform_id, content_type="cms_page", handle=handle,
                                                    titles={"en": title}, bodies={"en": body}, active=True, sort_order=index))
                    await session.commit()
                async with factory() as erp_session:
                    async with factories["catalog"]() as catalog_session:
                        for suffix in ("a", "b"):
                            site = await storefront_publishing.create_site(
                                erp_session, tenant_id=tenant_ids[suffix], code="main",
                                name=f"T07 {suffix.upper()} storefront")
                            await erp_session.commit()
                            page = await storefront_publishing.create_page(
                                erp_session, tenant_id=tenant_ids[suffix], site_id=site["id"],
                                slug=f"t07-{suffix}", title=f"T07 {suffix.upper()} storefront",
                                template="product_grid")
                            await erp_session.commit()
                            draft = await storefront_publishing.save_draft(
                                erp_session, tenant_id=tenant_ids[suffix], page_id=page["id"],
                                base_revision=page["draft_revision"], schema_version=1,
                                template="product_grid", modules=[], context="merchant",
                                actor_id=tenant_ids[suffix])
                            await erp_session.commit()
                            await storefront_publishing.publish_draft(
                                erp_session, tenant_id=tenant_ids[suffix], page_id=page["id"],
                                draft_revision=draft["revision"], expected_published_revision=0,
                                context="merchant", actor_id=tenant_ids[suffix],
                                catalog_db=catalog_session)
                            await erp_session.commit()
        print(f"READY ERP=http://127.0.0.1:{PORT} EMAIL={EMAIL} PASSWORD={PASSWORD} SQLITE={root}", flush=True)
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, stop.set)
        await stop.wait()
    finally:
        server.should_exit = True
        await server_task
        await mesh.aclose()
        await redis.aclose()
        httpx.AsyncClient = real_async_client
        for engine in engines.values():
            await engine.dispose()
        shutil.rmtree(root)


async def _return(value):
    return value


if __name__ == "__main__":
    asyncio.run(main())
