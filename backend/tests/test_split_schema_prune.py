"""Safety tests for reconciling additive split-database bootstraps."""

import pytest
from sqlalchemy import (Column, DateTime, Integer, JSON, MetaData, String, Table,
                        inspect, select, text)
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import create_async_engine

from thor_platform import db_bindings as bind
from thor.scripts import split_databases as split


class _Dialect:
    def __init__(self, name):
        self.name = name


class _Connection:
    def __init__(self, name):
        self.dialect = _Dialect(name)
        self.statements = []

    async def execute(self, statement):
        self.statements.append(str(statement))


class _PostgresConnection:
    def __init__(self, *, null_rows=0):
        self.dialect = postgresql.dialect()
        self.statements = []
        self.null_rows = null_rows

    async def execute(self, statement, params=None):
        self.statements.append((statement, params))

    async def scalar(self, statement):
        self.statements.append((str(statement), None))
        return self.null_rows


@pytest.mark.asyncio
async def test_migration_service_context_is_postgres_only():
    postgres = _Connection("postgresql")
    sqlite = _Connection("sqlite")

    await split._set_service_context(postgres)
    await split._set_service_context(sqlite)

    assert postgres.statements == ["SET LOCAL app.is_service = 'true'"]
    assert sqlite.statements == []


@pytest.mark.asyncio
async def test_bootstrap_rls_application_is_postgres_only():
    postgres = _Connection("postgresql")
    sqlite = _Connection("sqlite")

    await split._apply_rls(postgres, bind.ORDER)
    await split._apply_rls(sqlite, bind.ORDER)

    assert any("FORCE ROW LEVEL SECURITY" in statement
               for statement in postgres.statements)
    assert sqlite.statements == []


@pytest.mark.asyncio
async def test_bootstrap_rls_is_strictly_scoped_to_the_requested_owner():
    """A split bootstrap must never rewrite legacy Agent/platform policies."""
    postgres = _Connection("postgresql")

    await split._apply_rls(postgres, bind.ORDER)

    statements = "\n".join(postgres.statements)
    assert '"payment_refund_receipts"' in statements
    assert '"erp_yunexpress_booking_receipts"' not in statements
    assert '"agent_control_applications"' not in statements


@pytest.mark.asyncio
async def test_add_required_json_column_uses_typed_backfill():
    metadata = MetaData()
    table = Table(
        "orders", metadata,
        Column("b2b_quote_snapshot", JSON, nullable=False, default=dict),
    )
    conn = _PostgresConnection()

    await split._add_missing_column(conn, table, table.c.b2b_quote_snapshot)

    assert "ADD COLUMN IF NOT EXISTS" in str(conn.statements[0][0])
    assert "NOT NULL" not in str(conn.statements[0][0])
    update = conn.statements[1][0].compile(dialect=conn.dialect)
    assert "UPDATE orders" in str(update)
    assert update.params == {"b2b_quote_snapshot": {}}
    assert update.binds["b2b_quote_snapshot"].type._type_affinity is JSON
    assert "SET NOT NULL" in str(conn.statements[2][0])


@pytest.mark.asyncio
async def test_add_required_column_refuses_populated_table_without_default():
    metadata = MetaData()
    table = Table(
        "orders", metadata,
        Column("required_value", String(36), nullable=False),
    )
    conn = _PostgresConnection(null_rows=3)

    with pytest.raises(RuntimeError, match="no model default for 3 existing rows"):
        await split._add_missing_column(conn, table, table.c.required_value)


@pytest.mark.asyncio
async def test_schema_prune_command_uses_admin_url(monkeypatch):
    calls = []

    monkeypatch.setattr(
        split, "_targets", lambda: {bind.CATALOG: "runtime-url"})
    monkeypatch.setattr(
        split, "_admin_url", lambda db_name: f"admin-url-{db_name}")

    async def fake_prune(url, db_name):
        calls.append((url, db_name))

    monkeypatch.setattr(split, "_schema_prune", fake_prune)

    assert await split._schema_command(prune=True) == 0
    assert calls == [("admin-url-catalog", bind.CATALOG)]


async def _tables(engine):
    async with engine.connect() as conn:
        return await conn.run_sync(lambda c: set(inspect(c).get_table_names()))


def test_copy_order_is_fk_topological_for_order_domain():
    names = split._copy_order(bind.ORDER)
    assert names.index("orders") < names.index("order_items")
    assert names.index("orders") < names.index("shipments")
    assert names.index("shipments") < names.index("shipment_items")


@pytest.mark.asyncio
async def test_copy_table_preserves_json_and_datetime_types(tmp_path):
    metadata = MetaData()
    table = Table(
        "typed_rows", metadata,
        Column("id", Integer, primary_key=True),
        Column("happened_at", DateTime, nullable=False),
        Column("payload", JSON, nullable=False),
        Column("label", String, nullable=False),
    )
    from datetime import datetime, timezone
    when = datetime(2026, 8, 21, 12, 34, 56, tzinfo=timezone.utc)
    source_url = f"sqlite+aiosqlite:///{tmp_path}/source.db"
    target_url = f"sqlite+aiosqlite:///{tmp_path}/target.db"
    source = create_async_engine(source_url)
    target = create_async_engine(target_url)
    try:
        for engine in (source, target):
            async with engine.begin() as conn:
                await conn.run_sync(metadata.create_all)
        async with source.begin() as conn:
            await conn.execute(table.insert(), {
                "id": 1, "happened_at": when,
                "payload": {"items": ["a", 2]}, "label": "typed",
            })
        assert await split._copy_table(source, target, table) == 1
        async with target.connect() as conn:
            row = (await conn.execute(select(table))).one()
        assert isinstance(row.happened_at, datetime)
        assert row.happened_at.replace(tzinfo=timezone.utc) == when
        assert row.payload == {"items": ["a", 2]}
    finally:
        await source.dispose()
        await target.dispose()


@pytest.mark.asyncio
async def test_schema_prune_removes_only_empty_foreign_tables(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path}/catalog.db"
    await split._bootstrap(url, bind.CATALOG)
    engine = create_async_engine(url)
    try:
        async with engine.begin() as conn:
            await conn.execute(text('CREATE TABLE "orders" (id TEXT PRIMARY KEY)'))

        missing, extra, counts = await split._schema_verify(url, bind.CATALOG)
        assert not missing
        assert extra == {"orders"}
        assert counts == {"orders": 0}

        await split._schema_prune(url, bind.CATALOG)
        assert await _tables(engine) == set(bind.tables_of(bind.CATALOG))
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_schema_prune_refuses_nonempty_foreign_tables(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path}/catalog.db"
    await split._bootstrap(url, bind.CATALOG)
    engine = create_async_engine(url)
    try:
        async with engine.begin() as conn:
            await conn.execute(text('CREATE TABLE "orders" (id TEXT PRIMARY KEY)'))
            await conn.execute(text('INSERT INTO "orders" (id) VALUES (\'o1\')'))

        with pytest.raises(RuntimeError, match="non-empty foreign tables"):
            await split._schema_prune(url, bind.CATALOG)
        assert "orders" in await _tables(engine)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_schema_prune_refuses_missing_owned_table(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path}/catalog.db"
    await split._bootstrap(url, bind.CATALOG)
    engine = create_async_engine(url)
    try:
        async with engine.begin() as conn:
            await conn.execute(text('DROP TABLE "products"'))

        with pytest.raises(RuntimeError, match="missing owned tables"):
            await split._schema_prune(url, bind.CATALOG)
    finally:
        await engine.dispose()
