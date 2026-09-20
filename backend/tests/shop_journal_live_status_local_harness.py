"""Disposable real service mesh for T16 buyer journal live-status acceptance."""
from __future__ import annotations

import asyncio
import json
import os
import signal
import tempfile
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

os.environ.update(
    ENV="test", EVENT_BUS="redis", SANDBOX_BACKEND="local",
    JWT_SECRET="journal-live-status-acceptance-secret-32-bytes",
    JWT_ACTIVE_KID="journal-live-status", DATABASE_URL="sqlite+aiosqlite:///:memory:",
    DB_ALLOW_SHARED_FALLBACK="true", ANALYTICS_PG_FALLBACK_ENABLED="true",
    REQUIRE_EMAIL_CODE="false", STRIPE_SHOP_KEY="sk_test_journal_live_status",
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
from MAPstore.backend.domain.catalog_models import Product, ProductVariant, ShopBlogPost
from MAPstore.backend.domain.commerce_order_models import ShippingZone
from MAPstore.backend.domain.content_product_models import ShopBlogProductLink

PORT = int(os.getenv("T16_JOURNAL_API_PORT", "8398"))
FRONTEND_PORT = int(os.getenv("T16_JOURNAL_FRONTEND_PORT", "5398"))
PASSWORD = "Str0ng!Passw0rd"
MERCHANTS = (("journal-live-a@example.com", "Journal Live A", "journal-live-a"),
             ("journal-live-b@example.com", "Journal Live B", "journal-live-b"))


async def _return(value):
    return value


async def _seed(session, tenant_id: str, suffix: str):
    zone = ShippingZone(tenant_id=tenant_id, name="US only", countries=["US"],
                        currency="USD", base_fee_cents=500)
    session.add(zone)
    await session.flush()
    states = {}
    for state, active, stock in (("available", True, 7), ("out-of-stock", True, 0),
                                 ("destination", True, 7), ("retired", False, 7)):
        product = Product(tenant_id=tenant_id, slug=f"{suffix}-{state}",
                          name=f"{suffix} {state} product", price_cents=1500,
                          currency="USD", stock=0, active=active, zone_id=zone.id)
        session.add(product)
        await session.flush()
        variant = ProductVariant(tenant_id=tenant_id, product_id=product.id,
                                 sku=f"{suffix.upper()}-{state.upper()}",
                                 price_cents=2300, stock=stock, active=True)
        session.add(variant)
        await session.flush()
        states[state] = {"product_id": product.id, "variant_id": variant.id}
    post = ShopBlogPost(tenant_id=tenant_id, slug="shared-guide",
                        title=f"{suffix} live guide", body=f"{suffix} real journal body",
                        author=f"{suffix} editor", status="published",
                        published_at=datetime(2026, 9, 11))
    session.add(post)
    await session.flush()
    for state in states.values():
        session.add(ShopBlogProductLink(tenant_id=tenant_id, post_id=post.id,
                                        merchant_tenant_id=tenant_id,
                                        product_id=state["product_id"],
                                        variant_id=state["variant_id"]))
    session.add(ShopBlogPost(tenant_id=tenant_id, slug="private-draft",
                             title="Private draft", body="DO NOT PUBLISH",
                             status="draft"))
    return {"post_id": post.id, "slug": post.slug, "states": states}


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
    root = Path(tempfile.mkdtemp(prefix="map-t16-journal-live-status-"))
    engines = {name: create_async_engine(f"sqlite+aiosqlite:///{root / f'{name}.db'}")
               for name in LOGICAL_DBS}
    for engine in engines.values():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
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
    db.session_factory, db.SessionLocal = session_factory, factory
    db.session_maker, db.get_db = lambda name: factories[name], get_db
    storefront_internal_api._raw_get_db = get_db
    shop_common_mod._shopid_locks = {}
    apps = {"platform": platform_main.app, "shop-catalog": catalog_app,
            "shop-order": order_app, "shop-support": support_app,
            "shop-erp": erp_app, "agent": agent_app}
    real_client = httpx.AsyncClient

    class Mesh(httpx.AsyncBaseTransport):
        def __init__(self):
            self.transports = {host: ASGITransport(app=app) for host, app in apps.items()}
        async def handle_async_request(self, request):
            transport = self.transports.get(request.url.host)
            if not transport:
                raise httpx.ConnectError("isolated mesh has no route", request=request)
            return await transport.handle_async_request(request)
        async def aclose(self):
            for transport in self.transports.values():
                await transport.aclose()

    mesh = Mesh()
    httpx.AsyncClient = lambda *args, **kwargs: real_client(*args, transport=mesh, **kwargs)
    server = uvicorn.Server(uvicorn.Config(platform_main.app, host="127.0.0.1",
                                           port=PORT, lifespan="off", log_level="warning"))
    task = asyncio.create_task(server.serve())
    for _ in range(100):
        if server.started:
            break
        await asyncio.sleep(0.05)
    if not server.started:
        raise RuntimeError("journal live-status listener did not start")
    seeded = {}
    try:
        async with real_client(base_url=f"http://127.0.0.1:{PORT}", trust_env=False) as client:
            for email, name, slug in MERCHANTS:
                response = await client.post("/v1/auth/register", json={
                    "email": email, "password": PASSWORD, "tenant_name": name})
                if response.is_error:
                    raise RuntimeError(f"registration failed: {response.status_code} {response.text}")
                tenant_id = response.json()["tenant_id"]
                async with factory() as session:
                    session.add(SellerShop(tenant_id=tenant_id, store_name=name,
                                           store_slug=slug, status="active"))
                    seeded[slug] = await _seed(session, tenant_id, slug)
                    await session.commit()
        seed_file = Path(os.getenv("T16_JOURNAL_SEED_FILE",
                                   "/private/tmp/map-t16-buyer-content/seed.json"))
        seed_file.parent.mkdir(parents=True, exist_ok=True)
        seed_file.write_text(json.dumps(seeded), encoding="utf-8")
        print(f"READY T16_JOURNAL_API=http://127.0.0.1:{PORT} "
              f"FRONTEND=http://127.0.0.1:{FRONTEND_PORT} SEED_FILE={seed_file} "
              f"SQLITE={root}", flush=True)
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
        await mesh.aclose()
        await redis.aclose()
        httpx.AsyncClient = real_client
        for engine in engines.values():
            await engine.dispose()
        print(f"CLEANED T16_JOURNAL_SQLITE={root}", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
