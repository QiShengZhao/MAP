"""Isolated, browser-facing storefront editor acceptance harness.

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
from datetime import datetime, timedelta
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
from thor.domain.models import SellerShop
from MAPstore.backend.domain.catalog_models import Product, ProductVariant, ShopBlogPost
from MAPstore.backend.domain.content_product_models import ShopBlogProductLink
from thor_platform.db_bindings import CATALOG


PORT = 8197
EMAIL = "storefront-merchant@example.com"
PASSWORD = "Str0ng!Passw0rd"


async def main() -> None:
    from thor.platform import main as platform_main
    from thor_platform import db, redis_client
    from MAPstore.services import shop_common as shop_common_mod
    from MAPstore.services.shop_catalog.main import app as catalog_app
    from MAPstore.services.shop_order.main import app as order_app
    from MAPstore.services.shop_support.main import app as support_app
    from MAPstore.services.shop_erp.main import app as erp_app
    from thor.main import app as agent_app
    from MAPstore.services.shop_erp import storefront_internal_api

    existing_root = None  # Always seed a new disposable journal fixture.
    root = Path(existing_root) if existing_root else Path(tempfile.mkdtemp(prefix="map-journal-acceptance-"))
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
                for suffix, slug in (("a", "journal-shop-a"), ("b", "journal-shop-b")):
                    registration = await client.post("/v1/auth/register", json={"email": f"journal-{suffix}@example.com", "password": PASSWORD, "tenant_name": f"Journal Merchant {suffix}"})
                    if registration.is_error:
                        raise RuntimeError(f"local registration failed: {registration.status_code}")
                    tenant_id = registration.json()["tenant_id"]
                    async with factory() as session:
                        session.add(SellerShop(tenant_id=tenant_id, store_name=f"Journal Merchant {suffix}", store_slug=slug, status="active"))
                        await session.commit()
                    # Fixture-only writes to the real owning Catalog database;
                    # no API substitutions and no Platform/Catalog mirrors.
                    async with factories[CATALOG]() as session:
                        product = Product(id=f"journal-product-{suffix}", tenant_id=tenant_id, slug="shared-product", name=f"Journal product {suffix}", price_cents=1500, currency="USD", stock=0, active=True)
                        session.add(product)
                        await session.flush()
                        session.add(ProductVariant(id=f"journal-sku-{suffix}", tenant_id=tenant_id, product_id=product.id, sku=f"JOURNAL-{suffix.upper()}", options={"Size": "M"}, price_cents=2300, stock=7, active=True))
                        post = ShopBlogPost(id=f"journal-post-{suffix}", tenant_id=tenant_id, slug="shared-guide", title=f"Merchant {suffix.upper()} shared guide", body=f"Isolated merchant {suffix.upper()} journal body.", author=f"Author {suffix.upper()}", status="published", published_at=datetime(2026, 9, 10))
                        session.add(post)
                        await session.flush()
                        session.add(ShopBlogProductLink(tenant_id=tenant_id, post_id=post.id, merchant_tenant_id=tenant_id, product_id=product.id, variant_id=f"journal-sku-{suffix}"))
                        session.add(ShopBlogPost(tenant_id=tenant_id, slug="private-draft", title="Private draft", body=f"DO NOT PUBLISH {suffix}", status="draft"))
                        if suffix == "a":
                            for index in range(1, 14):
                                session.add(ShopBlogPost(tenant_id=tenant_id, slug=f"guide-{index}", title=f"A guide {index}", body=f"A published guide {index}", status="published", published_at=datetime(2026, 9, 10) - timedelta(days=index)))
                        await session.commit()
        print(f"READY JOURNAL=http://127.0.0.1:{PORT} SQLITE={root}", flush=True)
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
