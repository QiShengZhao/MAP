"""Real PostgreSQL migration/persistence gate for T14 decision facts."""
import importlib.util
import os
import uuid
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import MetaData, String, Table, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine


def _migration():
    path = Path(__file__).resolve().parents[1] / "alembic" / "versions" / (
        "20260911_0206_after_sales_decision_facts.py")
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
async def decision_reason_pg():
    raw = os.getenv("T14_DECISION_REASON_PG_URL") or os.getenv(
        "COMMERCE_RECEIPT_TEST_URL")
    if not raw:
        pytest.skip("set T14_DECISION_REASON_PG_URL to local PostgreSQL")
    url = make_url(raw).set(drivername="postgresql+asyncpg")
    if url.host not in {"127.0.0.1", "localhost"} or url.database != "postgres":
        raise ValueError("T14 PG gate requires local PostgreSQL postgres database")
    schema = "t14_decision_" + uuid.uuid4().hex
    admin = create_async_engine(url)
    engine = create_async_engine(
        url, connect_args={"server_settings": {"search_path": schema + ",public"}})
    try:
        async with admin.begin() as conn:
            await conn.execute(text(f"CREATE SCHEMA {schema}"))
        async with engine.begin() as conn:
            def create_legacy_tables(sync_conn):
                metadata = MetaData()
                Table("refund_requests", metadata,
                      sa_column("id"), sa_column("tenant_id"),
                      sa_column("user_id"),
                      sa_column("order_id"), schema=schema)
                Table("return_requests", metadata,
                      sa_column("id"), sa_column("tenant_id"),
                      sa_column("user_id"),
                      sa_column("order_id"), schema=schema)
                metadata.create_all(sync_conn)

            await conn.run_sync(create_legacy_tables)

            def apply_migration(sync_conn):
                with Operations.context(MigrationContext.configure(sync_conn)):
                    _migration().upgrade()
                    _migration().upgrade()

            await conn.run_sync(apply_migration)
        yield engine
    finally:
        await engine.dispose()
        async with admin.begin() as conn:
            await conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
        await admin.dispose()


def sa_column(name: str):
    # Legacy acceptance tables only need the columns that migration discovery
    # requires; they intentionally do not model payment or buyer payloads.
    from sqlalchemy import Column
    return Column(name, String(128), primary_key=(name == "id"))


@pytest.mark.asyncio
async def test_postgres_migration_adds_idempotent_decision_columns(decision_reason_pg):
    async with decision_reason_pg.begin() as conn:
        tenant_a = "t14-a-" + uuid.uuid4().hex[:29]
        tenant_b = "t14-b-" + uuid.uuid4().hex[:29]
        await conn.execute(text(
            "SELECT set_config('app.tenant_id', :tenant, true)"),
            {"tenant": tenant_a})
        trusted_tenant = await conn.scalar(
            text("SELECT current_setting('app.tenant_id', true)"))
        assert trusted_tenant == tenant_a
        columns = {
            name for name in await conn.run_sync(
                lambda sync_conn: [column["name"] for column in inspect(
                    sync_conn).get_columns("refund_requests")])}
        assert {"tenant_id", "decision_reason", "decision_operation_key"} <= columns
        await conn.execute(text(
            "INSERT INTO refund_requests "
            "(id, tenant_id, user_id, order_id, decision_reason, "
            "decision_operation_key) "
            "SELECT 'r1', current_setting('app.tenant_id', true), 'buyer-a', 'o1', "
            ":reason, :op"),
            {"reason": "policy verified", "op": "erp:refund:r1:rejected"})
        row = (await conn.execute(text(
            "SELECT tenant_id, decision_reason, decision_operation_key FROM "
            "refund_requests WHERE id='r1' AND tenant_id = "
            "current_setting('app.tenant_id', true)"))).one()
        assert row == (tenant_a, "policy verified", "erp:refund:r1:rejected")

        await conn.execute(text(
            "SELECT set_config('app.tenant_id', :tenant, true)"),
            {"tenant": tenant_b})
        cross_tenant = await conn.execute(text(
            "SELECT id FROM refund_requests WHERE id='r1' AND tenant_id = "
            "current_setting('app.tenant_id', true)"))
        assert cross_tenant.first() is None
