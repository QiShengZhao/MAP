"""Isolated T08 draft reliability browser acceptance harness.

Run from the repository root. It creates per-service temporary SQLite files,
uses the real ASGI applications and service-mesh transport, then serves the
main application at http://127.0.0.1:8000. No production service or database
is contacted. Stop with Ctrl-C to remove the temporary database directory.
"""
from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import importlib.util
import sys
import tempfile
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
from MAPstore.services.shop_erp import storefront_publishing
from MAPstore.backend.domain.c5_storefront_models import ErpStorefrontPageDraft


PORT = 18208
FRONTEND_PORT = 15208
EMAIL = "storefront-merchant@example.com"
PASSWORD = "Str0ng!Passw0rd"


async def main() -> None:
    os.environ.update(VITE_API_TARGET=f"http://127.0.0.1:{PORT}", VITE_API_BASE="")
    # The repository intentionally has both shop_common.py and a shop_common/
    # namespace. Register the real shared module with the namespace path so
    # Catalog can import its real content_attribution submodule in this harness.
    common_path = Path(__file__).resolve().parents[2] / "MAPstore" / "services" / "shop_common.py"
    common_spec = importlib.util.spec_from_file_location("MAPstore.services.shop_common", common_path, submodule_search_locations=[str(common_path.parent / "shop_common")])
    common_module = importlib.util.module_from_spec(common_spec)
    common_module.__path__ = [str(common_path.parent / "shop_common")]
    sys.modules["MAPstore.services.shop_common"] = common_module
    common_spec.loader.exec_module(common_module)
    from app import main as platform_main
    from thor_platform import db, redis_client
    from MAPstore.services import shop_common as shop_common_mod
    from MAPstore.services.shop_catalog.main import app as catalog_app
    from MAPstore.services.shop_order.main import app as order_app
    from MAPstore.services.shop_support.main import app as support_app
    from MAPstore.services.shop_erp.main import app as erp_app
    from agent.main import app as agent_app
    from MAPstore.services.shop_erp import storefront_internal_api

    existing_root = os.getenv("MAP_STOREFRONT_ACCEPTANCE_DIR")
    root = Path(existing_root) if existing_root else Path(tempfile.mkdtemp(prefix="map-storefront-acceptance-"))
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
    frontend = subprocess.Popen(
        ["npm", "run", "dev", "--workspace", "@shop/erp", "--", "--host", "127.0.0.1", "--port", str(FRONTEND_PORT)],
        cwd=Path(__file__).resolve().parents[2] / "MAPstore" / "webfront", env=os.environ.copy(),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )

    try:
        async with real_async_client(base_url=f"http://127.0.0.1:{PORT}", trust_env=False) as client:
            if not existing_root:
                registration = await client.post("/v1/auth/register", json={"email": EMAIL, "password": PASSWORD, "tenant_name": "Local Storefront Merchant"})
                if registration.is_error:
                    raise RuntimeError(f"local registration failed: {registration.status_code} {registration.text}")
                tenant_id = registration.json()["tenant_id"]
                async with factory() as session:
                    session.add(SellerShop(tenant_id=tenant_id, store_name="Local Storefront Merchant", store_slug="local-storefront", status="active"))
                    await session.commit()
                async with factory() as session:
                    site = await storefront_publishing.create_site(session, tenant_id=tenant_id, code="main", name="T08 Draft Reliability Store")
                    await session.commit()
                    page = await storefront_publishing.create_page(session, tenant_id=tenant_id, site_id=site["id"], slug="t08-reliability", title="T08 Draft Reliability Home", template="product_grid")
                    await session.commit()
                    draft_row = await session.scalar(select(ErpStorefrontPageDraft).where(
                        ErpStorefrontPageDraft.tenant_id == tenant_id,
                        ErpStorefrontPageDraft.page_id == page["id"]))
                    draft_row.revision = 1
                    draft_row.schema_version = 1
                    draft_row.template = "product_grid"
                    draft_row.updated_by = tenant_id
                    draft_row.modules = [{
                            "id": "t08-unknown-fixture", "type": "retired_campaign",
                            "config": {"keep": "unknown-config", "nested": {"safe": True}},
                            "visibility": {"enabled": True, "countries": []},
                        }]
                    await session.commit()
                    write_page = await storefront_publishing.create_page(
                        session, tenant_id=tenant_id, site_id=site["id"], slug="t08-write",
                        title="T08 Draft Write Home", template="product_grid")
                    await session.commit()
        print(f"READY ERP=http://127.0.0.1:{FRONTEND_PORT} API=http://127.0.0.1:{PORT} EMAIL={EMAIL} PASSWORD={PASSWORD} SQLITE={root}", flush=True)
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, stop.set)
        await stop.wait()
    finally:
        frontend.terminate()
        try:
            frontend.wait(timeout=10)
        except subprocess.TimeoutExpired:
            frontend.kill()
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
