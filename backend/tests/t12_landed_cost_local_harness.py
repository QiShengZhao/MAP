"""Isolated real-service fixture for T12 landed-cost browser acceptance."""
from __future__ import annotations

import asyncio
import os
import signal
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

from cryptography.fernet import Fernet

os.environ.update(
    ENV="test", EVENT_BUS="redis", SANDBOX_BACKEND="local",
    JWT_SECRET="shopfront-collection-acceptance-secret-32-bytes",
    JWT_ACTIVE_KID="collection-acceptance", DATABASE_URL="sqlite+aiosqlite:///:memory:",
    DB_ALLOW_SHARED_FALLBACK="true", ANALYTICS_PG_FALLBACK_ENABLED="true",
    REQUIRE_EMAIL_CODE="false", STRIPE_SHOP_KEY="sk_test_collection_acceptance",
    SECRET_ENCRYPTION_KEYS=Fernet.generate_key().decode(),
)

import fakeredis.aioredis
import httpx
import uvicorn
from fastapi import FastAPI, Request
from httpx import ASGITransport
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from thor_platform.config import settings
from thor.security.secret_box import ENVELOPE_VERSION, get_secret_box
from thor.domain.models import SellerShop
from thor_platform.db_base import Base
from thor_platform.db_bindings import LOGICAL_DBS, PLATFORM, TABLE_DB
from MAPstore.backend.domain import (  # noqa: F401
    c4_product_model, c5_storefront_models, c6_ugc_models, catalog_models,
    commerce_order_models, d3_inventory_integrity, d4_openapi_models,
    d6_data_transfer, e1_notifications, e2_customers, e3_b2b, e4_apac,
    erp_models, fulfillment_saga_models, order_event_models, support_models,
)
from MAPstore.backend.domain.commerce_order_models import (PaymentChannel,
                                                            ShippingZone,
                                                            TaxRule)
from MAPstore.backend.domain.catalog_models import Product, ShopCategory
from MAPstore.backend.domain.c4_product_model import ProductBundleItem


PORT = int(os.environ.get("T12_HARNESS_PORT", "8203"))
CONTROL_PORT = int(os.environ.get("T12_CONTROL_PORT", str(PORT + 1)))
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


async def _seed(client, factory) -> dict:
    tenant_a, headers_a = await _account(client, factory, suffix="a", slug="collection-shop-a")
    tenant_b, headers_b = await _account(client, factory, suffix="b", slug="collection-shop-b")
    async with factory() as db:
        bound = ShopCategory(tenant_id=tenant_a, name="Bound category", slug="bound-category", active=True)
        empty = ShopCategory(tenant_id=tenant_a, name="Empty category", slug="empty-category", active=True)
        retired = ShopCategory(tenant_id=tenant_a, name="Retired category", slug="retired-category", active=True)
        other = ShopCategory(tenant_id=tenant_a, name="Other category", slug="other-category", active=True)
        foreign = ShopCategory(tenant_id=tenant_b, name="Foreign category", slug="foreign-category", active=True)
        zone_a = ShippingZone(id="t12-zone-a", tenant_id=tenant_a, name="A tracked", countries=["US", "CA"],
                              base_fee_cents=700, addl_item_fee_cents=150,
                              brokerage_fee_cents=0,
                              currency="USD")
        zone_b = ShippingZone(id="t12-zone-b", tenant_id=tenant_b, name="B tracked", countries=["US", "CA"],
                              base_fee_cents=900, addl_item_fee_cents=200,
                              brokerage_fee_cents=275,
                              currency="USD")
        zone_unknown = ShippingZone(id="t12-zone-unknown", tenant_id=tenant_a, name="A unquoted", countries=["GB"],
                                    base_fee_cents=700, addl_item_fee_cents=150,
                                    brokerage_fee_cents=None, currency="USD")
        db.add_all([bound, empty, retired, other, foreign, zone_a, zone_b,
                    zone_unknown])
        await db.flush()
        db.add_all([
            Product(id="t12-bound-one", tenant_id=tenant_a, name="Bound Product One", price_cents=1100, stock=8,
                    currency="USD", active=True, category_id=bound.id, zone_id=zone_a.id,
                    payment_provider="stripe", waffo_product_id="t12-bound-one"),
            Product(id="t12-bound-two", tenant_id=tenant_a, name="Bound Product Two", price_cents=1200, stock=8,
                    currency="USD", active=True, category_id=bound.id, zone_id=zone_a.id,
                    payment_provider="stripe", waffo_product_id="t12-bound-two"),
            Product(id="t12-unquoted", tenant_id=tenant_a, name="A Unquoted Product", price_cents=1300, stock=8,
                    currency="USD", active=True, category_id=other.id, zone_id=zone_unknown.id,
                    payment_provider="stripe", waffo_product_id="t12-unquoted"),
            Product(id="t12-a-other", tenant_id=tenant_a, name="A Other Product", price_cents=1300, stock=8,
                    currency="USD", active=True, category_id=other.id, zone_id=zone_a.id,
                    payment_provider="stripe", waffo_product_id="t12-a-other"),
            Product(id="t12-retired", tenant_id=tenant_a, name="Retired Product", price_cents=1400, stock=8,
                    currency="USD", active=False, category_id=retired.id, zone_id=zone_a.id,
                    payment_provider="stripe", waffo_product_id="t12-retired"),
            Product(id="t12-foreign", tenant_id=tenant_b, name="Foreign Product", price_cents=2100, stock=8,
                    currency="USD", active=True, category_id=foreign.id, zone_id=zone_b.id,
                    payment_provider="stripe", waffo_product_id="t12-foreign"),
            Product(id="t12-bundle", tenant_id=tenant_a, name="A Starter Bundle", price_cents=2500, stock=8,
                    currency="USD", active=True, category_id=bound.id, zone_id=zone_a.id,
                    product_kind="bundle", payment_provider="stripe",
                    waffo_product_id="t12-bundle"),
        ])
        db.add_all([
            TaxRule(tenant_id=tenant_a, country="US", name="A US DDP", rate_bps=700,
                    duty_rate_bps=200, incoterm="DDP", active=True),
            TaxRule(tenant_id=tenant_a, country="CA", name="A CA DDU", rate_bps=1300,
                    duty_rate_bps=300, incoterm="DDU", active=True),
            TaxRule(tenant_id=tenant_a, country="GB", name="A GB test authority", rate_bps=0,
                    duty_rate_bps=0, incoterm="DDP", active=True),
            TaxRule(tenant_id=tenant_b, country="US", name="B US DDP", rate_bps=800,
                    duty_rate_bps=100, incoterm="DDP", active=True),
            TaxRule(tenant_id=tenant_b, country="CA", name="B CA DDU", rate_bps=1500,
                    duty_rate_bps=400, incoterm="DDU", active=True),
        ])
        db.add_all([
            ProductBundleItem(id="t12-bundle-line", tenant_id=tenant_a,
                              parent_id="t12-bundle", child_id="t12-bound-one",
                              qty=1),
        ])
        box = get_secret_box()
        assert box is not None
        db.add(PaymentChannel(
            id="t12-payment-channel", provider="t12_acceptance",
            display_name="T12 acceptance only", enabled=True,
            countries=["US", "CA", "GB"], currencies=["USD"], priority=1,
            secret_ciphertext=box.encrypt("t12_acceptance_only"),
            secret_masked=box.mask("t12_acceptance_only"),
            key_version=ENVELOPE_VERSION, capabilities={"card": True},
        ))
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
    return {"tenant_a": tenant_a, "tenant_b": tenant_b,
            "bound_product": "t12-bound-one", "foreign_product": "t12-foreign",
            "unquoted_product": "t12-unquoted", "bundle_product": "t12-bundle",
            "bundle_child_one": "t12-bound-one", "bundle_child_two": "t12-bound-two"}


async def main() -> None:
    from app import main as platform_main
    from thor_platform import db, redis_client
    from MAPstore.services import shop_common as shop_common_mod
    from MAPstore.services.shop_catalog.main import app as catalog_app
    from MAPstore.services.shop_order.main import app as order_app
    from MAPstore.services.shop_support.main import app as support_app
    from MAPstore.services.shop_erp.main import app as erp_app
    from agent.main import app as agent_app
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
    fixture: dict = {}
    control_token = "t12-local-db-control"
    control_app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @control_app.post("/control/tax-rule")
    async def _t12_tax_rule(payload: dict, request: Request):
        if request.headers.get("x-t12-control-token") != control_token:
            from fastapi import HTTPException
            raise HTTPException(403, "T12 control token required")
        async with factory() as db:
            row = await db.scalar(select(TaxRule).where(
                TaxRule.tenant_id == payload["tenant_id"],
                TaxRule.country == payload["country"]))
            if row is None:
                from fastapi import HTTPException
                raise HTTPException(404, "tax rule not found")
            row.rate_bps = int(payload["rate_bps"])
            row.duty_rate_bps = int(payload.get("duty_rate_bps", row.duty_rate_bps))
            await db.commit()
            return {"ok": True, "country": row.country, "rate_bps": row.rate_bps}

    @control_app.post("/control/bundle")
    async def _t12_bundle(payload: dict, request: Request):
        if request.headers.get("x-t12-control-token") != control_token:
            from fastapi import HTTPException
            raise HTTPException(403, "T12 control token required")
        from MAPstore.services.shop_catalog.product_model import set_bundle_items
        async with factory() as db:
            await set_bundle_items(
                db, tenant_id=fixture["tenant_a"],
                product_id=fixture["bundle_product"], items=payload["items"])
            await db.commit()
            return {"ok": True, "bundle_product": fixture["bundle_product"]}

    @control_app.get("/fixture")
    async def _t12_fixture(request: Request):
        if request.headers.get("x-t12-control-token") != control_token:
            from fastapi import HTTPException
            raise HTTPException(403, "T12 control token required")
        return fixture

    config = uvicorn.Config(platform_main.app, host="127.0.0.1", port=PORT, lifespan="off", log_level="warning")
    control_config = uvicorn.Config(control_app, host="127.0.0.1", port=CONTROL_PORT, lifespan="off", log_level="warning")
    server = uvicorn.Server(config)
    control_server = uvicorn.Server(control_config)
    server_task = asyncio.create_task(server.serve())
    control_task = asyncio.create_task(control_server.serve())
    for _ in range(100):
        if server.started and control_server.started:
            break
        await asyncio.sleep(0.05)
    if not server.started or not control_server.started:
        raise RuntimeError("local ASGI listener did not start")
    try:
        async with real_async_client(base_url=f"http://127.0.0.1:{PORT}", trust_env=False) as client:
            fixture.update(await _seed(client, factory))
        print(f"READY BACKEND=http://127.0.0.1:{PORT} CONTROL=http://127.0.0.1:{CONTROL_PORT} SQLITE={root} "
              f"T12_FIXTURE={fixture} T12_CONTROL_TOKEN=t12-local-db-control",
              flush=True)
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, stop.set)
        await stop.wait()
    finally:
        server.should_exit = True
        control_server.should_exit = True
        await asyncio.gather(server_task, control_task)
        await mesh.aclose()
        await redis.aclose()
        httpx.AsyncClient = real_async_client
        for engine in engines.values():
            await engine.dispose()


async def _return(value):
    return value


if __name__ == "__main__":
    asyncio.run(main())
