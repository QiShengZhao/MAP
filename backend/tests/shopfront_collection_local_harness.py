"""Isolated real-service fixture for storefront collection binding acceptance."""
from __future__ import annotations

import asyncio
import os
import signal
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

os.environ.update(
    ENV="test", EVENT_BUS="redis", SANDBOX_BACKEND="local",
    JWT_SECRET="shopfront-collection-acceptance-secret-32-bytes",
    JWT_ACTIVE_KID="collection-acceptance", DATABASE_URL="sqlite+aiosqlite:///:memory:",
    DB_ALLOW_SHARED_FALLBACK="true", ANALYTICS_PG_FALLBACK_ENABLED="true",
    REQUIRE_EMAIL_CODE="false", STRIPE_SHOP_KEY="sk_test_collection_acceptance",
)

import fakeredis.aioredis
import httpx
import uvicorn
from httpx import ASGITransport
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from thor_platform.config import settings
from thor.domain.models import SellerShop
from thor_platform.db_base import Base
from thor_platform.db_bindings import LOGICAL_DBS, PLATFORM, TABLE_DB
from MAPstore.backend.domain import (  # noqa: F401
    c4_product_model, c5_storefront_models, c6_ugc_models, catalog_models,
    commerce_order_models, d3_inventory_integrity, d4_openapi_models,
    d6_data_transfer, e1_notifications, e2_customers, e3_b2b, e4_apac,
    erp_models, fulfillment_saga_models, order_event_models, support_models,
)
from MAPstore.backend.domain.catalog_models import Product, ShopCategory


PORT = 8201
PASSWORD = "Str0ng!Passw0rd"


async def _account(client, factory, *, suffix: str, slug: str):
    email = f"collection-{suffix}@example.com"
    registration = await client.post("/v1/auth/register", json={
        "email": email, "password": PASSWORD, "tenant_name": f"Collection Merchant {suffix}",
    })
    if registration.is_error:
        raise RuntimeError(f"registration {suffix} failed: {registration.status_code} {registration.text}")
    tenant_id = registration.json()["tenant_id"]
    login = await client.post("/v1/auth/login", json={"email": email, "password": PASSWORD})
    if login.is_error:
        raise RuntimeError(f"login {suffix} failed: {login.status_code} {login.text}")
    async with factory() as db:
        db.add(SellerShop(tenant_id=tenant_id, store_name=f"Collection Merchant {suffix}",
                          store_slug=slug, status="active"))
        await db.commit()
    return tenant_id, {"Authorization": f"Bearer {login.json()['access_token']}"}


async def _publish_collection(client, headers, *, code: str, slug: str, modules: list[dict]) -> None:
    site = await client.post("/v1/erp/storefront/sites", headers=headers,
                             json={"code": code, "name": f"{code} storefront"})
    if site.is_error:
        raise RuntimeError(f"create site failed: {site.status_code} {site.text}")
    page = await client.post("/v1/erp/storefront/pages", headers=headers, json={
        "site_id": site.json()["site"]["id"], "slug": slug,
        "title": f"{slug} storefront", "template": "product_grid",
    })
    if page.is_error:
        raise RuntimeError(f"create page failed: {page.status_code} {page.text}")
    page_id = page.json()["page"]["id"]
    draft = await client.put(f"/v1/erp/storefront/pages/{page_id}/draft", headers=headers, json={
        "base_revision": 0, "schema_version": 1, "template": "product_grid", "modules": modules,
    })
    if draft.is_error:
        raise RuntimeError(f"save draft failed: {draft.status_code} {draft.text}")
    published = await client.post(f"/v1/erp/storefront/pages/{page_id}/publish", headers=headers, json={
        "draft_revision": draft.json()["draft"]["revision"], "expected_published_revision": 0,
    })
    if published.is_error:
        raise RuntimeError(f"publish release failed: {published.status_code} {published.text}")


async def _seed(client, factory) -> None:
    tenant_a, headers_a = await _account(client, factory, suffix="a", slug="collection-shop-a")
    tenant_b, headers_b = await _account(client, factory, suffix="b", slug="collection-shop-b")
    async with factory() as db:
        bound = ShopCategory(tenant_id=tenant_a, name="Bound category", slug="bound-category", active=True)
        empty = ShopCategory(tenant_id=tenant_a, name="Empty category", slug="empty-category", active=True)
        retired = ShopCategory(tenant_id=tenant_a, name="Retired category", slug="retired-category", active=True)
        other = ShopCategory(tenant_id=tenant_a, name="Other category", slug="other-category", active=True)
        foreign = ShopCategory(tenant_id=tenant_b, name="Foreign category", slug="foreign-category", active=True)
        db.add_all([bound, empty, retired, other, foreign])
        await db.flush()
        db.add_all([
            Product(tenant_id=tenant_a, name="Bound Product One", price_cents=1100, stock=8,
                    currency="USD", active=True, category_id=bound.id),
            Product(tenant_id=tenant_a, name="Bound Product Two", price_cents=1200, stock=8,
                    currency="USD", active=True, category_id=bound.id),
            Product(tenant_id=tenant_a, name="A Other Product", price_cents=1300, stock=8,
                    currency="USD", active=True, category_id=other.id),
            Product(tenant_id=tenant_a, name="Retired Product", price_cents=1400, stock=8,
                    currency="USD", active=False, category_id=retired.id),
            Product(tenant_id=tenant_b, name="Foreign Product", price_cents=2100, stock=8,
                    currency="USD", active=True, category_id=foreign.id),
        ])
        await db.commit()
        fixture = {"bound": bound.id, "empty": empty.id, "retired": retired.id,
                   "foreign": foreign.id}
    visible = {"enabled": True, "countries": []}
    await _publish_collection(client, headers_a, code="collection-a", slug="collection-shop-a", modules=[
        {"id": "bound_collection", "type": "collection", "config": {
            "title": "Bound collection", "category_id": fixture["bound"], "limit": 1}, "visibility": visible},
        {"id": "empty_collection", "type": "collection", "config": {
            "title": "Empty collection", "category_id": fixture["empty"], "limit": 8}, "visibility": visible},
        {"id": "retired_collection", "type": "collection", "config": {
            "title": "Retired collection", "category_id": fixture["retired"], "limit": 8}, "visibility": visible},
    ])
    await _publish_collection(client, headers_b, code="collection-b", slug="collection-shop-b", modules=[
        {"id": "foreign_collection", "type": "collection", "config": {
            "title": "Foreign collection", "category_id": fixture["foreign"], "limit": 8}, "visibility": visible},
    ])
    # This simulates a category retired after a valid immutable release was published.
    async with factory() as db:
        category = await db.get(ShopCategory, fixture["retired"])
        category.active = False
        await db.commit()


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

    root = Path(tempfile.mkdtemp(prefix="map-shopfront-collection-"))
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

    for key, value in {"PLATFORM_SERVICE_URL": "http://platform", "CATALOG_SERVICE_URL": "http://shop-catalog",
                       "ORDER_SERVICE_URL": "http://shop-order", "SUPPORT_SERVICE_URL": "http://shop-support",
                       "ERP_SERVICE_URL": "http://shop-erp", "AGENT_SERVICE_URL": "http://agent"}.items():
        setattr(settings, key, value)
    redis_client.get_redis = lambda: _return(redis)
    redis_client.redis_client = redis
    db.session_factory = session_factory
    db.SessionLocal = factory
    db.session_maker = lambda name: factories[name]
    db.get_db = get_db
    storefront_internal_api._raw_get_db = get_db
    shop_common_mod._shopid_locks = {}
    service_apps = {"platform": platform_main.app, "shop-catalog": catalog_app, "shop-order": order_app,
                    "shop-support": support_app, "shop-erp": erp_app, "agent": agent_app}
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
            await _seed(client, factory)
        print(f"READY BACKEND=http://127.0.0.1:{PORT} SQLITE={root}", flush=True)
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


async def _return(value):
    return value


if __name__ == "__main__":
    asyncio.run(main())
