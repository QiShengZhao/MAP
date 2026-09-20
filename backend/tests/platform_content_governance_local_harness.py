"""Isolated real service mesh for T16 article-content governance acceptance."""
from __future__ import annotations

import asyncio
import json
import os
import signal
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

os.environ.update(
    ENV="test", EVENT_BUS="redis", SANDBOX_BACKEND="local",
    JWT_SECRET="content-governance-local-secret-32-bytes",
    JWT_ACTIVE_KID="content-governance", DATABASE_URL="sqlite+aiosqlite:///:memory:",
    DB_ALLOW_SHARED_FALLBACK="true", ANALYTICS_PG_FALLBACK_ENABLED="true",
    REQUIRE_EMAIL_CODE="false", STRIPE_SHOP_KEY="sk_test_content_governance",
)

import fakeredis.aioredis
import httpx
import uvicorn
from httpx import ASGITransport
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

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
from MAPstore.backend.domain.catalog_models import Product, ProductVariant, ShopBlogPost
from MAPstore.backend.domain.content_product_models import ShopBlogProductLink

PORT = int(os.getenv("T16_CONTENT_API_PORT", "8337"))
FRONTEND_PORT = int(os.getenv("T16_CONTENT_FRONTEND_PORT", "5337"))
PASSWORD = "Str0ng!Passw0rd"
MERCHANTS = (
    ("content-a@example.com", "Content Merchant A", "content-a"),
    ("content-b@example.com", "Content Merchant B", "content-b"),
)
PLATFORM_ADMIN = ("content-platform@example.com", "Content Platform Admin")


async def _return(value):
    return value


async def _seed_content(session, tenant_id: str, prefix: str):
    product = Product(tenant_id=tenant_id, slug=f"{prefix}-product",
                      name=f"{prefix} real product", price_cents=1299,
                      currency="USD", stock=10, active=True)
    session.add(product)
    await session.flush()
    variant = ProductVariant(tenant_id=tenant_id, product_id=product.id,
                             sku=f"{prefix.upper()}-SKU-1", stock=5, active=True)
    session.add(variant)
    await session.flush()
    rows = []
    for suffix, status in (("draft", "draft"), ("review", "submitted")):
        post = ShopBlogPost(
            tenant_id=tenant_id, slug=f"{prefix}-{suffix}",
            title=f"{prefix} {suffix} article", excerpt="real excerpt",
            body="real journal body", author=f"{prefix} editor", status=status)
        session.add(post)
        await session.flush()
        session.add(ShopBlogProductLink(
            tenant_id=tenant_id, post_id=post.id, merchant_tenant_id=tenant_id,
            product_id=product.id, variant_id=variant.id))
        rows.append(post)
    await session.flush()
    return product, variant, rows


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
    root = Path(tempfile.mkdtemp(prefix="map-t16-content-governance-"))
    engines = {name: create_async_engine(
        f"sqlite+aiosqlite:///{root / f'{name}.db'}") for name in LOGICAL_DBS}
    for engine in engines.values():
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
    factories = {name: async_sessionmaker(engine, expire_on_commit=False)
                 for name, engine in engines.items()}
    binds = {mapper.class_: engines[TABLE_DB.get(mapper.local_table.name, PLATFORM)]
             for mapper in Base.registry.mappers}
    factory = async_sessionmaker(engines[PLATFORM], binds=binds, expire_on_commit=False)

    @asynccontextmanager
    async def session_factory():
        async with factory() as session:
            yield session

    async def get_db():
        async with factory() as session:
            yield session

    for key, value in {"PLATFORM_SERVICE_URL": "http://platform",
                       "CATALOG_SERVICE_URL": "http://shop-catalog",
                       "ORDER_SERVICE_URL": "http://shop-order",
                       "SUPPORT_SERVICE_URL": "http://shop-support",
                       "ERP_SERVICE_URL": "http://shop-erp",
                       "AGENT_SERVICE_URL": "http://agent"}.items():
        setattr(settings, key, value)
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    redis_client.get_redis = lambda: _return(redis)
    redis_client.redis_client = redis
    db.session_factory = session_factory
    db.SessionLocal = factory
    db.session_maker = lambda name: factories[name]
    db.get_db = get_db
    storefront_internal_api._raw_get_db = get_db
    shop_common_mod._shopid_locks = {}

    apps = {"platform": platform_main.app, "shop-catalog": catalog_app,
            "shop-order": order_app, "shop-support": support_app,
            "shop-erp": erp_app, "agent": agent_app}
    real_async_client = httpx.AsyncClient

    class ServiceMesh(httpx.AsyncBaseTransport):
        def __init__(self):
            self.transports = {host: ASGITransport(app=app)
                               for host, app in apps.items()}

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
        raise RuntimeError("isolated content governance listener did not start")
    seeded = {}
    try:
        async with real_async_client(base_url=f"http://127.0.0.1:{PORT}",
                                     trust_env=False) as client:
            for email, name, prefix in MERCHANTS:
                response = await client.post("/v1/auth/register", json={
                    "email": email, "password": PASSWORD, "tenant_name": name})
                if response.is_error:
                    raise RuntimeError(f"merchant registration failed: {response.status_code} {response.text}")
                tenant_id = response.json()["tenant_id"]
                async with factory() as session:
                    session.add(SellerShop(tenant_id=tenant_id, store_name=name,
                                           store_slug=prefix, status="active"))
                    product, variant, posts = await _seed_content(session, tenant_id, prefix)
                    await session.commit()
                seeded[prefix] = {"tenant_id": tenant_id, "product_id": product.id,
                                  "variant_id": variant.id,
                                  "draft_id": posts[0].id, "submitted_id": posts[1].id,
                                  "submitted_slug": posts[1].slug}
            response = await client.post("/v1/auth/register", json={
                "email": PLATFORM_ADMIN[0], "password": PASSWORD,
                "tenant_name": PLATFORM_ADMIN[1]})
            if response.is_error:
                raise RuntimeError(f"platform registration failed: {response.status_code} {response.text}")
            async with factory() as session:
                platform_user = await session.scalar(select(User).where(
                    User.email == PLATFORM_ADMIN[0]))
                platform_user.is_platform_admin = True
                await session.commit()
        print(f"READY T16_ERP=http://127.0.0.1:{PORT} "
              f"FRONTEND=http://127.0.0.1:{FRONTEND_PORT} PASSWORD={PASSWORD} "
              f"MERCHANT_A={MERCHANTS[0][0]} MERCHANT_B={MERCHANTS[1][0]} "
              f"PLATFORM_ADMIN={PLATFORM_ADMIN[0]} CASES={seeded} SQLITE={root}", flush=True)
        seed_file = Path(os.getenv("T16_CONTENT_SEED_FILE",
                                   "/private/tmp/map-t16-content-governance/seed.json"))
        seed_file.parent.mkdir(parents=True, exist_ok=True)
        seed_file.write_text(json.dumps(seeded), encoding="utf-8")
        print(f"SEED_FILE={seed_file}", flush=True)
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop.set)
            except NotImplementedError:
                pass
        await stop.wait()
    finally:
        server.should_exit = True
        await task
        await redis.aclose()
        for engine in engines.values():
            await engine.dispose()
        print(f"CLEANED T16_CONTENT_SQLITE={root}", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
