"""Independent Commerce owner fixtures; no legacy/Thor app or credentials.

The convenience business session routes tables to four separate SQLite files.
Owner background tasks still receive a single-owner session factory. Redis is
in-process fakeredis, and accidental provider/service network calls fail closed.
"""
import socket
from unittest.mock import patch

import fakeredis.aioredis
import pytest
from pydantic_settings import BaseSettings
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


def _defaults_only_init(self, **values):
    """Load the first Commerce settings import without .env/live credentials."""
    if type(self).__module__ == "MAPstore.core.config":
        defaults = {name: field.get_default(call_default_factory=True)
                    for name, field in type(self).model_fields.items()}
        values.pop("_env_file", None)
        return _settings_init(self, _env_file=None, **{**defaults, **values})
    return _settings_init(self, **values)


_settings_init = BaseSettings.__init__
with patch.object(BaseSettings, "__init__", _defaults_only_init):
    from MAPstore.core.config import CommerceSettings, settings

from MAPstore.backend.domain import (
    c4_product_model, c5_storefront_models, c6_ugc_models, catalog_models,
    commerce_order_models, content_product_models, d3_inventory_integrity,
    d4_openapi_models, d6_data_transfer, e1_notifications, e2_customers,
    e3_b2b, e4_apac, erp_models, fulfillment_saga_models,
    management_audit_models, marketing_models, order_event_models, order_models,
    seller_models, support_models, t15_signal_outbox,
)
from MAPstore.core import database, redis_client as redis_mod
from MAPstore.core.db_base import Base as CommerceBase
from MAPstore.core.db_bindings import ERP, LOGICAL_DBS, TABLE_DB


FIXTURE_TENANT = "commerce-business-fixture"
FIXTURE_INTERNAL_TOKEN = "commerce-business-regression-internal-test-only"
# TABLE_DB deliberately excludes these historical Agent execution tables.
# They are never created or bound in a Commerce business fixture.
_UNOWNED_AGENT_TABLES = frozenset({
    "erp_agent_actions", "erp_agent_approvals", "erp_agent_memories", "erp_agent_runs",
})


@pytest.fixture
async def db_engines(tmp_path):
    unknown = set(CommerceBase.metadata.tables) - TABLE_DB.keys() - _UNOWNED_AGENT_TABLES
    assert not unknown, f"Commerce fixture found unowned tables: {sorted(unknown)}"
    engines = {}
    try:
        for owner in sorted(LOGICAL_DBS):
            engine = create_async_engine(
                f"sqlite+aiosqlite:///{tmp_path / (owner + '.sqlite3')}")
            engines[owner] = engine
            tables = [table for name, table in CommerceBase.metadata.tables.items()
                      if TABLE_DB.get(name) == owner]
            async with engine.begin() as conn:
                await conn.run_sync(lambda sync, tables=tables:
                                    CommerceBase.metadata.create_all(sync, tables=tables))
        yield engines
    finally:
        for engine in engines.values():
            await engine.dispose()


@pytest.fixture
async def fake_redis():
    client = fakeredis.aioredis.FakeRedis(decode_responses=True)
    try:
        yield client
    finally:
        await client.aclose()


@pytest.fixture(autouse=True)
async def _isolated_runtime(monkeypatch, db_engines, fake_redis):
    defaults = {name: field.get_default(call_default_factory=True)
                for name, field in CommerceSettings.model_fields.items()}
    config = CommerceSettings(_env_file=None, **{
        **defaults, "ENV": "test", "COMMERCE_PLATFORM_TENANT_ID": FIXTURE_TENANT,
    })
    for name, value in config.model_dump().items():
        monkeypatch.setattr(settings, name, value)
    factories = {owner: async_sessionmaker(engine, expire_on_commit=False)
                 for owner, engine in db_engines.items()}

    def owner_factory(owner):
        if owner not in factories:
            raise ValueError(f"unknown Commerce fixture owner: {owner}")
        return factories[owner]

    def deny_network(*args, **kwargs):
        raise AssertionError("external network is forbidden in Commerce business regression fixtures")

    for owner, engine in db_engines.items():
        monkeypatch.setenv(f"{owner.upper()}_DATABASE_URL", str(engine.url))
    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", FIXTURE_INTERNAL_TOKEN)
    for suffix in ("APP_ID", "APP_SECRET", "SOURCE_KEY", "CUSTOMER_NUMBER", "BASE_URL"):
        monkeypatch.setenv("COMMERCE_YUNEXPRESS_" + suffix, "")
        monkeypatch.setenv("YUNEXPRESS_" + suffix, "")
    monkeypatch.setattr(database, "session_maker", owner_factory)
    monkeypatch.setattr(redis_mod, "_client", fake_redis)
    monkeypatch.setattr(socket, "create_connection", deny_network)
    monkeypatch.setattr(socket.socket, "connect", deny_network)
    monkeypatch.setattr(socket.socket, "connect_ex", deny_network)
    yield


@pytest.fixture
async def db_session(db_engines):
    binds = {table: db_engines[TABLE_DB[name]]
             for name, table in CommerceBase.metadata.tables.items() if name in TABLE_DB}
    factory = async_sessionmaker(binds=binds, expire_on_commit=False)
    async with factory() as session:
        # Old direct ERP helpers inspect AsyncSession.bind only for its dialect.
        # Keep that SQLite marker without a default sync bind: all actual SQL
        # remains table-routed and an unowned table still cannot obtain a bind.
        session.bind = db_engines[ERP]
        try:
            yield session
        finally:
            await session.rollback()


@pytest.fixture
async def client(monkeypatch):
    """Only the two Order owner routers needed by retained coupon/webhook cases.

    Identity transport/claims are explicit fixture facts. The real Commerce
    resolver, manager arming, internal credential gate and business routes run;
    no Identity database, mixed application, login or registration is mounted.
    """
    import httpx
    from fastapi import FastAPI, HTTPException
    from MAPstore.runtime import identity_client
    from MAPstore.services.shop_order import api, platform_admin_api

    def identity_for(token):
        if token not in {"fixture-manager", "fixture-buyer"}:
            raise HTTPException(401, "unknown business fixture identity")
        manager = token == "fixture-manager"
        return {"user_id": token, "tenant_id": FIXTURE_TENANT, "role": "owner",
                "account_type": "platform_manager" if manager else "personal",
                "actor_kind": "user", "commerce_admin": manager, "store_access": False}

    def claims(token):
        facts = identity_for(token)
        return {"sub": facts["user_id"], "tid": facts["tenant_id"],
                "role": facts["role"], "commerce_admin": facts["commerce_admin"]}

    async def live_identity(token, **kwargs):
        return identity_for(token)

    async def identity_rpc(path, dto_type, **kwargs):
        assert path == "/tenant", "fixture only implements the registered platform tenant DTO"
        return dto_type.model_validate({"tenant_id": FIXTURE_TENANT}).model_dump()

    monkeypatch.setattr(identity_client, "_verify_local_token", claims)
    monkeypatch.setattr(identity_client, "_request_identity", live_identity)
    monkeypatch.setattr(identity_client.commerce_identity_owner_client, "_get", identity_rpc)
    app = FastAPI()
    app.include_router(api.router)
    app.include_router(platform_admin_api.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                base_url="http://order.fixture", headers={
                                    "x-internal-token": FIXTURE_INTERNAL_TOKEN,
                                    "x-platform-tenant-id": FIXTURE_TENANT,
                                }) as http_client:
        yield http_client


@pytest.fixture
async def catalog_rpc(monkeypatch):
    """Catalog transport fixture reflecting committed, Catalog-only SQL rows."""
    from sqlalchemy import select
    from MAPstore.backend.domain.catalog_models import Product, ProductVariant
    from MAPstore.core.db_bindings import CATALOG
    from MAPstore.runtime.catalog_client import catalog_client
    from MAPstore.services.shop_catalog.snapshots import product_snapshot, variant_snapshot

    async def call(method, path, **kwargs):
        assert method == "POST"
        ids = kwargs["json"]["product_ids"]
        async with database.session_for(CATALOG) as db:
            if path == "/internal/catalog/products-brief":
                rows = (await db.scalars(select(Product).where(Product.id.in_(ids)))).all()
                return {"products": [product_snapshot(row) for row in rows]}
            assert path == "/internal/catalog/variants-brief", "unknown fixture Catalog RPC"
            rows = (await db.scalars(select(ProductVariant).where(ProductVariant.product_id.in_(ids)))).all()
            return {"variants": [variant_snapshot(row) for row in rows]}

    monkeypatch.setattr(settings, "COMMERCE_CATALOG_SERVICE_URL", "http://catalog.fixture")
    monkeypatch.setattr(catalog_client, "_call", call)
    yield
