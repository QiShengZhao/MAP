"""Isolated, browser-facing merchant checkout acceptance harness.

Run from the repository root. It creates per-service temporary SQLite files,
uses the real ASGI applications and service-mesh transport, then serves the
main application at http://127.0.0.1:8197. No production service or database
is contacted. Stop with Ctrl-C to remove the temporary database directory.
"""
from __future__ import annotations

import asyncio
import json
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
from thor_platform.db_bindings import CATALOG, LOGICAL_DBS, ORDER, PLATFORM, TABLE_DB
from MAPstore.backend.domain import (  # noqa: F401
    c4_product_model, c5_storefront_models, c6_ugc_models, catalog_models,
    commerce_order_models, d3_inventory_integrity, d4_openapi_models,
    d6_data_transfer, e1_notifications, e2_customers, e3_b2b, e4_apac,
    erp_models, fulfillment_saga_models, order_event_models, support_models,
)
from thor.domain.models import SellerShop, Tenant, PLATFORM_TENANT_SLUG
from MAPstore.backend.domain.catalog_models import Product
from MAPstore.backend.domain.commerce_order_models import Order


PORT = 8197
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
    root = Path(existing_root) if existing_root else Path(tempfile.mkdtemp(prefix="map-merchant-checkout-acceptance-"))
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
                for suffix, slug in (("a", "checkout-shop-a"), ("b", "checkout-shop-b"), ("draft", "checkout-shop-draft")):
                    registration = await client.post("/v1/auth/register", json={"email": f"checkout-{suffix}@example.com", "password": PASSWORD, "tenant_name": f"Checkout Merchant {suffix}"})
                    if registration.is_error:
                        raise RuntimeError(f"local registration failed: {registration.status_code}")
                    tenant_id = registration.json()["tenant_id"]
                    tenant_ids[suffix] = tenant_id
                    async with factory() as session:
                        session.add(SellerShop(tenant_id=tenant_id, store_name=f"Checkout Merchant {suffix}", store_slug=slug,
                                               status="pending" if suffix == "draft" else "active"))
                        await session.commit()
                    if suffix in {"a", "b", "draft"}:
                        async with factories[CATALOG]() as session:
                            for index in range(1, 5):
                                session.add(Product(id=f"test-checkout-{suffix}-product-{index}", tenant_id=tenant_id,
                                    slug=f"test-checkout-{suffix}-product-{index}", name=f"TEST checkout {suffix.upper()} product {index}",
                                    description="Isolated checkout acceptance fixture; not commercial inventory.",
                                    price_cents=1000 + index, currency="USD", stock=5, active=True))
                            if suffix == "a":
                                session.add(Product(id="test-checkout-a-inactive", tenant_id=tenant_id,
                                    slug="test-checkout-a-inactive", name="TEST checkout inactive product",
                                    description="Isolated inactive checkout fixture; not commercial inventory.",
                                    price_cents=1999, currency="USD", stock=0, active=False))
                            await session.commit()
                # These Order rows are intentionally service-layer proof
                # fixtures. Their checkout URLs are inert and do not contact,
                # impersonate, or complete a payment provider.
                async with factories[ORDER]() as session:
                    proof_orders = {}
                    for suffix in ("a", "b"):
                        order = Order(tenant_id=f"test-checkout-buyer-{suffix}",
                                      seller_tenant_id=tenant_ids[suffix],
                                      user_id=f"test-checkout-buyer-{suffix}",
                                      order_no=f"TEST-CHECKOUT-PROOF-{suffix.upper()}",
                                      checkout_url=f"https://sandbox.invalid/checkout/{suffix}",
                                      checkout_idempotency_key=f"test-checkout-attempt-{suffix}")
                        session.add(order)
                        proof_orders[suffix] = order
                    await session.commit()
                    from MAPstore.services.shop_order import api as shop_order_api
                    proof_a = shop_order_api._checkout_response(proof_orders["a"])
                    proof_b = shop_order_api._checkout_response(proof_orders["b"])
                    now = shop_order_api.time.time()
                    original_time = shop_order_api.time.time
                    try:
                        shop_order_api.time.time = lambda: now - 301
                        expired = shop_order_api._checkout_response(proof_orders["a"])
                    finally:
                        shop_order_api.time.time = original_time
                    (root / "checkout-proofs.json").write_text(json.dumps({
                        "a": {key: proof_a[key] for key in ("order_id", "analytics_redirect_token",
                                                             "analytics_redirect_idempotency_key")},
                        "b": {key: proof_b[key] for key in ("order_id", "analytics_redirect_token",
                                                             "analytics_redirect_idempotency_key")},
                        "expired": {key: expired[key] for key in ("order_id", "analytics_redirect_token",
                                                                  "analytics_redirect_idempotency_key")},
                    }), encoding="utf-8")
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
