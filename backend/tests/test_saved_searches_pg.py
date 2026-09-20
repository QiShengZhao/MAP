"""Real PostgreSQL schema, RLS and uniqueness evidence for saved searches."""

import asyncio
import importlib.util
import os
import uuid
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.engine import make_url

from MAPstore.backend.domain.catalog_models import ShopSavedSearch


pytestmark = pytest.mark.asyncio


def _migration(name):
    path = Path(__file__).parents[1] / "alembic" / "versions" / name
    spec = importlib.util.spec_from_file_location(name[:-3], path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
async def saved_search_pg():
    raw_url = os.getenv("T09_SAVED_SEARCH_PG_URL") or os.getenv("COMMERCE_RECEIPT_TEST_URL")
    if not raw_url:
        pytest.skip("set T09_SAVED_SEARCH_PG_URL to isolated local PostgreSQL")
    url = make_url(raw_url).set(drivername="postgresql+asyncpg")
    if url.host not in {"127.0.0.1", "localhost"} or url.port != 55439 or url.database != "postgres":
        raise ValueError("T09 saved-search PG tests require local PostgreSQL on 127.0.0.1:55439/postgres")
    schema = "t09_saved_search_" + uuid.uuid4().hex
    role = "t09_saved_rls_" + uuid.uuid4().hex[:16]
    admin_engine = create_async_engine(url)
    # Keep this fixture schema-local.  Including public lets 0204s' idempotency
    # check see a same-named table from another test/database fixture and return
    # before creating the table in this random schema.
    engine = create_async_engine(url, connect_args={"server_settings": {"search_path": schema}})
    try:
        async with admin_engine.begin() as conn:
            await conn.execute(text(f"CREATE SCHEMA {schema}"))
        async with engine.begin() as conn:
            def migrate(sync_conn):
                migration_context = MigrationContext.configure(
                    sync_conn,
                    opts={
                        "version_table": "alembic_version",
                        "version_table_schema": schema,
                    },
                )
                migration_context._ensure_version_table()
                with Operations.context(migration_context):
                    _migration("20260911_0204s_shop_saved_searches.py").upgrade()
            await conn.run_sync(migrate)
            assert await conn.scalar(
                text(
                    "SELECT EXISTS ("
                    "SELECT 1 FROM pg_class c "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = :schema AND c.relname = :table_name"
                    ")"
                ),
                {"schema": schema, "table_name": "shop_saved_searches"},
            )
            assert await conn.scalar(
                text(
                    "SELECT EXISTS ("
                    "SELECT 1 FROM pg_class c "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = :schema AND c.relname = 'alembic_version'"
                    ")"
                ),
                {"schema": schema},
            )
        async with admin_engine.begin() as conn:
            await conn.execute(text(f"CREATE ROLE {role} NOLOGIN NOSUPERUSER"))
            await conn.execute(text(f"GRANT USAGE ON SCHEMA {schema} TO {role}"))
            await conn.execute(text(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {schema}.shop_saved_searches TO {role}"))
        yield schema, engine, admin_engine, role
    finally:
        await engine.dispose()
        async with admin_engine.begin() as conn:
            await conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
            await conn.execute(text(f"DROP ROLE IF EXISTS {role}"))
        await admin_engine.dispose()


async def test_saved_search_pg_rls_and_unique_key(saved_search_pg, tmp_path):
    schema, engine, admin_engine, role = saved_search_pg
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.execute(text(f"SET ROLE {role}"))
        await conn.execute(text("SELECT set_config('app.tenant_id', 'tenant-a', false)"))
        await conn.execute(text("SELECT set_config('app.is_service', 'false', false)"))
        await conn.execute(ShopSavedSearch.__table__.insert().values(
            id="saved-pg-a", tenant_id="tenant-a", user_id="buyer-a", query="Keyboard",
            search="q=keyboard%26country=US", search_key="q=keyboard%26country=US",
        ))
    async with engine.begin() as conn:
        await conn.execute(text(f"SET ROLE {role}"))
        await conn.execute(text("SELECT set_config('app.tenant_id', 'tenant-a', false)"))
        await conn.execute(text("SELECT set_config('app.is_service', 'false', false)"))
        with pytest.raises(IntegrityError):
            await conn.execute(ShopSavedSearch.__table__.insert().values(
                id="saved-pg-duplicate", tenant_id="tenant-a", user_id="buyer-a", query="Again",
                search="q=keyboard%26country=US", search_key="q=keyboard%26country=US",
            ))
    async with engine.begin() as conn:
        await conn.execute(text(f"SET ROLE {role}"))
        await conn.execute(text("SELECT set_config('app.tenant_id', 'tenant-a', false)"))
        await conn.execute(text("SELECT set_config('app.is_service', 'false', false)"))
        visible_a = (await conn.execute(select(ShopSavedSearch))).all()
        await conn.execute(text("SELECT set_config('app.tenant_id', 'tenant-b', false)"))
        visible_b = (await conn.execute(select(ShopSavedSearch))).all()
    assert len(visible_a) == 1 and visible_b == []
    async with admin_engine.begin() as conn:
        table_name = await conn.scalar(
            text("SELECT to_regclass(:qualified_name)"),
            {"qualified_name": f"{schema}.shop_saved_searches"},
        )
    assert table_name == f"{schema}.shop_saved_searches"
    report = Path("/private/tmp/map-t09-saved-search-pg")
    report.mkdir(parents=True, exist_ok=True)
    (report / "report.json").write_text('{"rls": true, "unique_key": true, "tenant_isolation": true}\n')
