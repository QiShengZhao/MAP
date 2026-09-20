"""Isolated real-service fixture for platform category mapping browser acceptance."""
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
    JWT_SECRET="platform-category-mapping-browser-secret-32-bytes",
    JWT_ACTIVE_KID="platform-category-mapping", DATABASE_URL="sqlite+aiosqlite:///:memory:",
    DB_ALLOW_SHARED_FALLBACK="true", ANALYTICS_PG_FALLBACK_ENABLED="true",
    REQUIRE_EMAIL_CODE="false", STRIPE_SHOP_KEY="sk_test_platform_category_mapping",
)

import fakeredis.aioredis
import httpx
import uvicorn
from httpx import ASGITransport
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from thor_platform.config import settings
from thor.domain.models import PLATFORM_TENANT_SLUG, SellerShop, Tenant, TenantMember, User
from thor_platform.db_base import Base
from thor_platform.db_bindings import CATALOG, LOGICAL_DBS, PLATFORM, TABLE_DB
from MAPstore.backend.domain import (  # noqa: F401
    c4_product_model, c5_storefront_models, c6_ugc_models, catalog_models,
    commerce_order_models, d3_inventory_integrity, d4_openapi_models,
    d6_data_transfer, e1_notifications, e2_customers, e3_b2b, e4_apac,
    erp_models, fulfillment_saga_models, order_event_models, support_models,
)
from MAPstore.backend.domain.catalog_models import PlatformCategoryMapping, ShopCategory

PORT = int(os.getenv("PLATFORM_MAPPING_API_PORT", "8897"))
FRONTEND_PORT = int(os.getenv("PLATFORM_MAPPING_FRONTEND_PORT", "5897"))
PASSWORD = "Str0ng!Passw0rd"
ADMIN = "mapping-admin@example.com"
MERCHANTS = (("mapping-a@example.com", "Mapping Merchant A", "mapping-a"),
             ("mapping-b@example.com", "Mapping Merchant B", "mapping-b"))


async def _return(value):
    return value


async def main() -> None:
    settings.CORS_ORIGINS = [f"http://127.0.0.1:{FRONTEND_PORT}"]
    settings.SECURE_COOKIES = False
    from app import main as platform_main
    from thor_platform import db, redis_client
    from MAPstore.services import shop_common as shop_common_mod
    from MAPstore.services.shop_catalog.main import app as catalog_app
    from MAPstore.services.shop_order.main import app as order_app
    from MAPstore.services.shop_support.main import app as support_app
    from MAPstore.services.shop_erp.main import app as erp_app
    from MAPstore.services.shop_erp import storefront_internal_api
    from agent.main import app as agent_app

    root = Path(tempfile.mkdtemp(prefix="map-platform-category-mapping-"))
    trace_path = Path(os.getenv("PLATFORM_MAPPING_TRACE", str(root / "mapping-request-trace.json")))
    engines = {name: create_async_engine(f"sqlite+aiosqlite:///{root / f'{name}.db'}")
               for name in LOGICAL_DBS}
    for engine in engines.values():
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
    factories = {name: async_sessionmaker(engine, expire_on_commit=False)
                 for name, engine in engines.items()}
    binds = {mapper.class_: engines[TABLE_DB.get(mapper.local_table.name, PLATFORM)]
             for mapper in Base.registry.mappers}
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

    apps = {"platform": platform_main.app, "shop-catalog": catalog_app,
            "shop-order": order_app, "shop-support": support_app,
            "shop-erp": erp_app, "agent": agent_app}
    platform_id_for_trace = None
    mapping_trace = []

    @catalog_app.middleware("http")
    async def mapping_request_trace(request, call_next):
        if "/marketplace/platform-category-mappings" not in request.url.path:
            return await call_next(request)
        response = await call_next(request)
        async with factories[CATALOG]() as session:
            rows = list((await session.scalars(select(PlatformCategoryMapping).where(
                PlatformCategoryMapping.tenant_id == platform_id_for_trace))).all()) \
                if platform_id_for_trace else []
        record = {
            "method": request.method,
            "path": request.url.path,
            "status": response.status_code,
            "mapping_id": request.path_params.get("mapping_id"),
            "db_mapping_ids": [row.id for row in rows],
            "db_mapping_count": len(rows),
        }
        mapping_trace.append(record)
        trace_path.parent.mkdir(parents=True, exist_ok=True)
        trace_path.write_text(json.dumps(mapping_trace, indent=2), encoding="utf-8")
        return response

    from fastapi.responses import JSONResponse

    @platform_main.app.get("/__platform_mapping_trace")
    async def platform_mapping_trace():
        return JSONResponse({"requests": mapping_trace})

    real_async_client = httpx.AsyncClient

    class ServiceMesh(httpx.AsyncBaseTransport):
        def __init__(self):
            self.transports = {host: ASGITransport(app=app) for host, app in apps.items()}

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
    server = uvicorn.Server(uvicorn.Config(platform_main.app, host="127.0.0.1", port=PORT,
                                            lifespan="off", log_level="warning"))
    task = asyncio.create_task(server.serve())
    for _ in range(100):
        if server.started:
            break
        await asyncio.sleep(0.05)
    if not server.started:
        raise RuntimeError("isolated mapping listener did not start")
    try:
        async with real_async_client(base_url=f"http://127.0.0.1:{PORT}", trust_env=False) as client:
            platform = Tenant(name="Mapping Platform", slug=PLATFORM_TENANT_SLUG,
                              commerce_kind="self_operated", plan="enterprise")
            async with factory() as session:
                session.add(platform)
                await session.commit()
                await session.refresh(platform)
                platform_id = platform.id
                platform_id_for_trace = platform_id
            for email, tenant_name, slug in MERCHANTS + ((ADMIN, "Mapping Platform Admin", "mapping-platform"),):
                response = await client.post("/v1/auth/register", json={
                    "email": email, "password": PASSWORD, "tenant_name": tenant_name})
                if response.is_error:
                    raise RuntimeError(f"registration failed: {response.status_code} {response.text}")
                tenant_id = response.json()["tenant_id"]
                async with factory() as session:
                    session.add(SellerShop(tenant_id=tenant_id, store_name=tenant_name,
                                           store_slug=slug, status="active"))
                    if email == ADMIN:
                        user = await session.scalar(select(User).where(User.email == email))
                        member = await session.scalar(select(TenantMember).where(TenantMember.user_id == user.id))
                        member.tenant_id = platform_id
                        user.is_platform_admin = True
                    await session.commit()
                if email != ADMIN:
                    async with factories[CATALOG]() as session:
                        session.add_all([
                            ShopCategory(id=f"{slug}-electronics", tenant_id=tenant_id,
                                         slug="electronics", name=f"{tenant_name} Electronics"),
                            ShopCategory(id=f"{slug}-accessories", tenant_id=tenant_id,
                                         slug="accessories", name=f"{tenant_name} Accessories"),
                        ])
                        await session.commit()
            async with factories[CATALOG]() as session:
                session.add(ShopCategory(id="platform-electronics", tenant_id=platform_id,
                                         slug="electronics", name="Platform Electronics"))
                await session.commit()
        print(f"READY PLATFORM=http://127.0.0.1:{PORT} FRONTEND=http://127.0.0.1:{FRONTEND_PORT} "
              f"ADMIN={ADMIN} MERCHANT_A={MERCHANTS[0][0]} MERCHANT_B={MERCHANTS[1][0]} "
              f"PASSWORD={PASSWORD} PLATFORM_CATEGORY=platform-electronics "
              f"A_CATEGORY=mapping-a-electronics A_ALT=mapping-a-accessories "
              f"B_CATEGORY=mapping-b-electronics SQLITE={root} TRACE={trace_path}", flush=True)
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
        httpx.AsyncClient = real_async_client
        for engine in engines.values():
            await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
