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
from MAPstore.backend.domain.catalog_models import Product


PORT = int(os.environ.get("MERCHANT_BEHAVIOR_PORT", "8197"))
DIRECTORY_SEED_COUNT = max(0, int(os.environ.get("MERCHANT_DIRECTORY_SEED_COUNT", "0")))
EMAIL = "storefront-merchant@example.com"
PASSWORD = "Str0ng!Passw0rd"


async def main() -> None:
    settings.CORS_ORIGINS = ["http://127.0.0.1:5198"]
    settings.SECURE_COOKIES = False  # Disposable loopback-only browser fixture.
    from thor.platform import main as platform_main
    from thor_platform import db, redis_client
    from MAPstore.services import shop_common as shop_common_mod
    from MAPstore.services.shop_catalog.main import app as catalog_app
    from MAPstore.services.shop_order.main import app as order_app
    from MAPstore.services.shop_support.main import app as support_app
    from MAPstore.services.shop_erp.main import app as erp_app
    from thor.main import app as agent_app
    from MAPstore.services.shop_erp import storefront_internal_api

    existing_root = None  # Disposable real-model fixtures, never production inventory.
    root = Path(existing_root) if existing_root else Path(tempfile.mkdtemp(prefix="map-merchant-behavior-acceptance-"))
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
                for suffix, slug in (("a", "behavior-shop-a"), ("b", "behavior-shop-b"), ("draft", "behavior-shop-draft")):
                    registration = await client.post("/v1/auth/register", json={"email": f"behavior-{suffix}@example.com", "password": PASSWORD, "tenant_name": f"Behavior Merchant {suffix}"})
                    if registration.is_error:
                        raise RuntimeError(f"local registration failed: {registration.status_code}")
                    tenant_id = registration.json()["tenant_id"]
                    async with factory() as session:
                        session.add(SellerShop(tenant_id=tenant_id, store_name=f"Behavior Merchant {suffix}", store_slug=slug,
                                               status="pending" if suffix == "draft" else "active"))
                        await session.commit()
                    if suffix in {"a", "b", "draft"}:
                        async with factories[CATALOG]() as session:
                            for index in range(1, 5):
                                session.add(Product(id=f"test-behavior-{suffix}-product-{index}", tenant_id=tenant_id,
                                    slug=f"test-behavior-{suffix}-product-{index}", name=f"TEST behavior {suffix.upper()} product {index}",
                                    description="Isolated behavior acceptance fixture; not commercial inventory.",
                                    price_cents=1000 + index, currency="USD", stock=5, active=True))
                            if suffix == "a":
                                session.add(Product(id="test-behavior-a-inactive", tenant_id=tenant_id,
                                    slug="test-behavior-a-inactive", name="TEST behavior inactive product",
                                    description="Isolated inactive behavior fixture; not commercial inventory.",
                                    price_cents=1999, currency="USD", stock=0, active=False))
                            await session.commit()
                if DIRECTORY_SEED_COUNT:
                    async with factories[PLATFORM]() as session:
                        for index in range(1, DIRECTORY_SEED_COUNT + 1):
                            tenant_id = f"merchant-directory-tenant-{index:03d}"
                            session.add(Tenant(
                                id=tenant_id,
                                name=f"Directory Acceptance Merchant {index:03d}",
                                slug=f"merchant-directory-{index:03d}",
                                commerce_kind="merchant",
                            ))
                            session.add(SellerShop(
                                tenant_id=tenant_id,
                                store_name=f"Directory Acceptance Merchant {index:03d}",
                                store_slug=f"merchant-directory-{index:03d}",
                                status="active",
                                description="Isolated merchant directory pagination fixture; not production data.",
                            ))
                        await session.commit()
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
