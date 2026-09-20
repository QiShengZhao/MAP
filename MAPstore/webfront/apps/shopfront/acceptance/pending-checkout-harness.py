"""Isolated real Shop/Order gateway for T13 browser acceptance.

This harness uses the real ASGI applications and a disposable SQLite mesh. It
does not call a payment provider or create a charge.
"""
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
    JWT_SECRET="t13-pending-checkout-acceptance-secret-32-bytes",
    JWT_ACTIVE_KID="t13-pending-checkout-acceptance", DATABASE_URL="sqlite+aiosqlite:///:memory:",
    DB_ALLOW_SHARED_FALLBACK="true", ANALYTICS_PG_FALLBACK_ENABLED="true",
    REQUIRE_EMAIL_CODE="false", STRIPE_SHOP_KEY="sk_test_t13_no_payment",
)

import fakeredis.aioredis
import httpx
import uvicorn
from httpx import ASGITransport
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from thor_platform.config import settings
from thor.domain.models import SellerShop, Tenant
from thor_platform.db_base import Base
from thor_platform.db_bindings import LOGICAL_DBS, PLATFORM, TABLE_DB
from MAPstore.backend.domain import (  # noqa: F401
    c4_product_model, c5_storefront_models, c6_ugc_models, catalog_models,
    commerce_order_models, d3_inventory_integrity, d4_openapi_models,
    d6_data_transfer, e1_notifications, e2_customers, e3_b2b, e4_apac,
    erp_models, fulfillment_saga_models, order_event_models, support_models,
)
from MAPstore.backend.domain.catalog_models import Product
from MAPstore.backend.domain.commerce_order_models import ShippingZone


PORT = int(os.environ.get("SHOPFRONT_T13_API_PORT", "8897"))
PRODUCT_ID = os.environ.get("SHOPFRONT_T13_PRODUCT", "test-checkout-a-product-4")


async def main() -> None:
    from app import main as platform_main
    from thor_platform import db, redis_client
    from MAPstore.services import shop_common as shop_common_mod
    from MAPstore.services.shop_catalog.main import app as catalog_app
    from MAPstore.services.shop_order.main import app as order_app
    from MAPstore.services.shop_support.main import app as support_app
    from MAPstore.services.shop_erp.main import app as erp_app
    from MAPstore.services.shop_erp import storefront_internal_api

    root = Path(os.environ.get("MAP_STOREFRONT_ACCEPTANCE_DIR", tempfile.mkdtemp(prefix="map-t13-real-")))
    root.mkdir(parents=True, exist_ok=True)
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
        "ERP_SERVICE_URL": "http://shop-erp",
    }.items():
        setattr(settings, key, value)
    settings.CORS_ORIGINS = ["http://127.0.0.1:5598", "http://localhost:5598"]
    settings.SECURE_COOKIES = False
    redis_client.get_redis = lambda: redis
    redis_client.redis_client = redis
    db.session_factory = session_factory
    db.SessionLocal = factory
    db.session_maker = lambda name: factories[name]
    db.get_db = get_db
    storefront_internal_api._raw_get_db = get_db
    shop_common_mod._shopid_locks = {}

    async with factory() as session:
        platform_tenant = Tenant(name="T13 Platform", slug="platform", plan="enterprise", commerce_kind="self_operated")
        shop_tenant = Tenant(name="T13 Local Storefront", slug="t13-local-storefront", plan="enterprise", commerce_kind="merchant")
        session.add_all([platform_tenant, shop_tenant])
        await session.flush()
        session.add(SellerShop(tenant_id=shop_tenant.id, store_name="T13 Local Storefront", store_slug="local-storefront", status="active"))
        session.add_all([
            ShippingZone(tenant_id=platform_tenant.id, name="T13 US platform zone", countries=["US"], base_fee_cents=1499, currency="USD", transit_min_business_days=3, transit_max_business_days=7),
            ShippingZone(tenant_id=shop_tenant.id, name="T13 US storefront zone", countries=["US"], base_fee_cents=1499, currency="USD", transit_min_business_days=3, transit_max_business_days=7),
        ])
        await session.commit()
    async with factories["catalog"]() as session:
        session.add(Product(
            id=PRODUCT_ID, tenant_id=shop_tenant.id, slug=PRODUCT_ID,
            name="T13 Real Pending Product", description="Isolated T13 acceptance fixture.",
            price_cents=4200, currency="USD", stock=5, active=True,
        ))
        await session.commit()

    apps = {
        "platform": platform_main.app, "shop-catalog": catalog_app,
        "shop-order": order_app, "shop-support": support_app, "shop-erp": erp_app,
    }
    real_client = httpx.AsyncClient

    class Mesh(httpx.AsyncBaseTransport):
        def __init__(self):
            self.transports = {host: ASGITransport(app=app) for host, app in apps.items()}
            self.lookup_calls = 0

        async def handle_async_request(self, request):
            transport = self.transports.get(request.url.host)
            if transport is None:
                raise httpx.ConnectError(f"T13 isolated mesh has no route for {request.url.host}", request=request)
            if request.url.host == "shop-order" and request.url.path.endswith("/guest/orders/lookup"):
                self.lookup_calls += 1
                scenario_path = root / "t13-lookup-scenario.json"
                if scenario_path.exists():
                    scenario = json.loads(scenario_path.read_text(encoding="utf-8"))
                    if self.lookup_calls == int(scenario.get("delay_call", -1)):
                        await asyncio.sleep(float(scenario.get("delay_seconds", 0)))
                        # Let the real gateway convert an unavailable upstream
                        # into its normal 502 response; do not substitute a
                        # browser response or invent an Order payload.
                        raise httpx.ConnectError("T13 isolated Order upstream unavailable", request=request)
            return await transport.handle_async_request(request)

        async def aclose(self):
            for transport in self.transports.values():
                await transport.aclose()

    mesh = Mesh()
    httpx.AsyncClient = lambda *args, **kwargs: real_client(*args, transport=mesh, **kwargs)
    server = uvicorn.Server(uvicorn.Config(platform_main.app, host="127.0.0.1", port=PORT, lifespan="off", log_level="warning"))
    task = asyncio.create_task(server.serve())
    for _ in range(200):
        if server.started:
            break
        await asyncio.sleep(0.05)
    if not server.started:
        raise RuntimeError("T13 isolated API did not start")
    print(f"READY api=http://127.0.0.1:{PORT} sqlite={root} product={PRODUCT_ID}", flush=True)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    try:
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
