"""SQLite contract and real PostgreSQL concurrency coverage for T15 receipts."""
from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import delete, inspect, select, text
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from thor.core.db import set_service_context, set_tenant_context
from thor.core import db as db_mod
from thor.core.db_bindings import ERP
import integration.commerce.shop_t15_signals as signals
from integration.commerce.shop_t15_signals import (
    T15ExceptionEmitter,
    emit_persisted_t15_exception,
)
from integration.commerce.t15_signal_outbox import T15SignalOutbox


def _migration_0208():
    path = Path(__file__).resolve().parents[3] / "integration/legacy/thor_alembic_versions/20260912_0208_t15_signal_outbox.py"
    spec = importlib.util.spec_from_file_location("t15_signal_0208", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _migration_0209():
    path = Path(__file__).resolve().parents[3] / "integration/legacy/thor_alembic_versions/20260912_0209_t15_signal_digest.py"
    spec = importlib.util.spec_from_file_location("t15_signal_0209", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_0208_policy_guard_is_definition_checked_and_ownership_aware():
    migration = _migration_0208()
    assert migration.POLICY_CREATED == "policy:tenant_isolation:created"
    assert migration.POLICY_REUSED == "policy:tenant_isolation:reused"
    expression = "(tenant_id = current_setting('app.tenant_id'::text, true) OR current_setting('app.is_service'::text, true) = 'true'::text)"
    assert migration._policy_fingerprint(expression) == migration._policy_fingerprint(
        f"({migration.POLICY_CONDITION})")
    source = Path(migration.__file__).read_text(encoding="utf-8")
    assert "policy definition mismatch" in source
    assert "policy ownership is ambiguous" in source


def _run_migration(sync_connection, callback):
    context = MigrationContext.configure(sync_connection)
    with Operations.context(context):
        callback()


async def _run_competing_writes(maker, *, tenant_id: str, event_key: str,
                                count: int = 24):
    async def one():
        async with maker() as session:
            return await emit_persisted_t15_exception(
                session, "search_error", request_id="t15-request",
                correlation_id="t15-correlation", tenant_id=tenant_id,
                merchant_id=tenant_id, market="US", dedupe_key=event_key)

    return await asyncio.gather(*(one() for _ in range(count)))


@pytest.mark.asyncio
async def test_sqlite_signal_receipt_is_cross_session_idempotent(tmp_path):
    db_path = tmp_path / "t15-signal-outbox.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_path}", connect_args={"timeout": 30},
    )
    async with engine.begin() as connection:
        await connection.run_sync(T15SignalOutbox.__table__.create)
    maker = async_sessionmaker(engine, expire_on_commit=False)

    results = await _run_competing_writes(
        maker, tenant_id="tenant-sqlite", event_key="search:shared-event")

    async with maker() as session:
        rows = (await session.scalars(select(T15SignalOutbox))).all()
        assert len(rows) == 1
        assert rows[0].dispatch_state == "pending"
        assert rows[0].payload["error_code"] == "search_error"
        assert rows[0].request_id == "t15-request"
    assert sum(result.persistent and not result.duplicate for result in results) == 1
    assert sum(result.persistent and result.duplicate for result in results) == len(results) - 1
    await engine.dispose()


@pytest.mark.asyncio
async def test_sqlite_0208_migration_round_trip_and_preexisting_fail_closed(tmp_path):
    migration = _migration_0208()
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/migration.db")
    async with engine.begin() as connection:
        await connection.run_sync(lambda sync: _run_migration(sync, migration.upgrade))
        assert await connection.run_sync(
            lambda sync: inspect(sync).has_table("erp_t15_signal_outbox"))
        await connection.run_sync(lambda sync: _run_migration(sync, migration.downgrade))
        assert not await connection.run_sync(
            lambda sync: inspect(sync).has_table("erp_t15_signal_outbox"))
        await connection.run_sync(lambda sync: _run_migration(sync, migration.upgrade))
    await engine.dispose()

    preexisting = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path}/preexisting.db")
    async with preexisting.begin() as connection:
        await connection.run_sync(
            lambda sync: T15SignalOutbox.__table__.create(sync))
        with pytest.raises(RuntimeError, match="already exists"):
            await connection.run_sync(
                lambda sync: _run_migration(sync, migration.upgrade))
    await preexisting.dispose()


@pytest.mark.asyncio
async def test_without_database_context_logs_explicit_non_persistent_degradation(caplog):
    emitter = T15ExceptionEmitter()
    with caplog.at_level("ERROR", logger="shop.t15.exceptions"):
        result = await emit_persisted_t15_exception(
            None, "payment_status_unknown", request_id="t15-no-db",
            tenant_id="tenant-no-db", dedupe_key="payment:no-db",
            emitter=emitter)
    assert result.persistent is False
    event = json.loads(caplog.records[-1].message)
    assert event["persistence"] == "non_persistent_degraded"
    assert event["durable_dedupe"] is False


@pytest.mark.asyncio
async def test_sqlite_0209_uses_full_digest_and_binds_tenant_claim(tmp_path, monkeypatch):
    migration_208 = _migration_0208()
    migration_209 = _migration_0209()
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/digest.db")
    async with engine.begin() as connection:
        await connection.run_sync(lambda sync: _run_migration(sync, migration_208.upgrade))
        await connection.run_sync(lambda sync: _run_migration(sync, migration_209.upgrade))
    maker = async_sessionmaker(engine, expire_on_commit=False)
    @asynccontextmanager
    async def owned(_db_name, _tenant_id):
        async with maker() as owner:
            yield owner
    monkeypatch.setattr(signals, "tenant_session_for", owned)
    long_a = "event:" + "a" * 320
    long_b = "event:" + "a" * 319 + "b"
    async with maker() as session:
        first = await emit_persisted_t15_exception(
            session, "search_error", tenant_id="tenant-a",
            trusted_tenant_id="tenant-a", source_db=ERP, dedupe_key=long_a)
        second = await emit_persisted_t15_exception(
            session, "search_error", tenant_id="tenant-a",
            trusted_tenant_id="tenant-a", source_db=ERP, dedupe_key=long_b)
    assert first.persistent and second.persistent
    assert not first.duplicate and not second.duplicate
    async with maker() as session:
        rows = (await session.scalars(select(T15SignalOutbox))).all()
        assert len(rows) == 2
        assert len({row.event_digest for row in rows}) == 2
        assert all(len(row.event_key) <= 255 for row in rows)
    await engine.dispose()


@pytest.mark.asyncio
async def test_t15_persistence_states_include_write_failed_and_commit_unknown(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/states.db")
    async with engine.begin() as connection:
        await connection.run_sync(T15SignalOutbox.__table__.create)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    @asynccontextmanager
    async def owned(_db_name, _tenant_id):
        async with maker() as owner:
            yield owner
    monkeypatch.setattr(signals, "tenant_session_for", owned)
    async with maker() as session:
        result = await emit_persisted_t15_exception(
            session, "search_error", tenant_id="tenant-state",
            trusted_tenant_id="tenant-state", source_db=ERP,
            dedupe_key="state-write")
        assert result.persistence_state == "persisted"

    @asynccontextmanager
    async def broken_owner(_db_name, _tenant_id):
        async with maker() as owner:
            original = owner.execute
            async def fail_execute(statement, *args, **kwargs):
                if "erp_t15_signal_outbox" in str(statement):
                    raise RuntimeError("write failed")
                return await original(statement, *args, **kwargs)
            owner.execute = fail_execute
            yield owner

    monkeypatch.setattr(signals, "tenant_session_for", broken_owner)
    async with maker() as session:
        failed = await emit_persisted_t15_exception(
            session, "search_error", tenant_id="tenant-state",
            trusted_tenant_id="tenant-state", source_db=ERP,
            dedupe_key="state-failed")
    assert failed.persistence_state == "write_failed"
    await engine.dispose()


@pytest.mark.asyncio
async def test_t15_commit_unknown_is_confirmed_when_commit_really_reached_database(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/confirmed.db")
    async with engine.begin() as connection:
        await connection.run_sync(T15SignalOutbox.__table__.create)
    maker = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def owner(_db_name, _tenant_id):
        async with maker() as session:
            original_commit = session.commit
            async def commit_then_lose_response():
                await original_commit()
                raise RuntimeError("response lost after commit")
            session.commit = commit_then_lose_response
            yield session

    monkeypatch.setattr(signals, "tenant_session_for", owner)
    async with maker() as session:
        result = await emit_persisted_t15_exception(
            session, "search_error", tenant_id="tenant-confirm",
            trusted_tenant_id="tenant-confirm", source_db=ERP,
            dedupe_key="confirmed-commit")
    assert result.persistent is True
    assert result.persistence_state == "persisted"
    await engine.dispose()


@pytest.mark.asyncio
async def test_t15_tenant_length_matches_outbox_boundary(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/tenant.db")
    async with engine.begin() as connection:
        await connection.run_sync(T15SignalOutbox.__table__.create)
    maker = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def owner(_db_name, _tenant_id):
        async with maker() as session:
            yield session
    monkeypatch.setattr(signals, "tenant_session_for", owner)
    tenant36 = "t" * 36
    tenant37 = "t" * 37
    async with maker() as session:
        accepted = await emit_persisted_t15_exception(
            session, "search_error", tenant_id=tenant36,
            trusted_tenant_id=tenant36, source_db=ERP, dedupe_key="tenant-36")
        rejected = await emit_persisted_t15_exception(
            session, "search_error", tenant_id=tenant37,
            trusted_tenant_id=tenant37, source_db=ERP, dedupe_key="tenant-37")
    assert accepted.persistent is True
    assert rejected.persistent is False
    assert rejected.persistence_state == "non_persistent_degraded"
    await engine.dispose()


@pytest.mark.asyncio
async def test_t15_commit_unknown_is_not_claimed_durable_when_receipt_cannot_be_confirmed(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/unknown.db")
    async with engine.begin() as connection:
        await connection.run_sync(T15SignalOutbox.__table__.create)
    maker = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def unknown_owner(_db_name, _tenant_id):
        async with maker() as owner:
            async def unknown_commit():
                raise RuntimeError("connection lost after commit")
            owner.commit = unknown_commit
            yield owner

    monkeypatch.setattr(signals, "tenant_session_for", unknown_owner)
    async with maker() as session:
        result = await emit_persisted_t15_exception(
            session, "search_error", tenant_id="tenant-state",
            trusted_tenant_id="tenant-state", source_db=ERP,
            dedupe_key="state-unknown")
    assert result.persistence_state == "commit_unknown"
    assert result.persistent is False
    await engine.dispose()


@pytest.mark.asyncio
async def test_t15_owner_session_does_not_commit_callers_dirty_transaction(tmp_path, monkeypatch):
    owner_engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/owner.db")
    caller_engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/caller.db")
    async with owner_engine.begin() as connection:
        await connection.run_sync(T15SignalOutbox.__table__.create)
    async with caller_engine.begin() as connection:
        await connection.execute(text("CREATE TABLE dirty_tx (id TEXT PRIMARY KEY)"))
    owner_maker = async_sessionmaker(owner_engine, expire_on_commit=False)
    caller_maker = async_sessionmaker(caller_engine, expire_on_commit=False)

    @asynccontextmanager
    async def owned(_db_name, _tenant_id):
        async with owner_maker() as owner:
            yield owner

    monkeypatch.setattr(signals, "tenant_session_for", owned)
    async with caller_maker() as caller:
        await caller.execute(text("INSERT INTO dirty_tx (id) VALUES ('uncommitted')"))
        result = await signals.emit_persisted_t15_exception(
            caller, "search_error", tenant_id="tenant-a",
            trusted_tenant_id="tenant-a", source_db=ERP, dedupe_key="dirty-check")
        assert result.persistent
        await caller.rollback()
    async with caller_maker() as caller:
        assert (await caller.scalar(text("SELECT count(*) FROM dirty_tx"))) == 0
    await owner_engine.dispose()
    await caller_engine.dispose()


@pytest.mark.asyncio
async def test_t15_rejects_unbound_cross_tenant_claim(tmp_path, monkeypatch):
    called = False

    @asynccontextmanager
    async def forbidden(_db_name, _tenant_id):
        nonlocal called
        called = True
        yield None

    monkeypatch.setattr(signals, "tenant_session_for", forbidden)
    result = await signals.emit_persisted_t15_exception(
        None, "search_error", tenant_id="tenant-a",
        trusted_tenant_id="tenant-b", source_db=ERP, dedupe_key="cross-tenant")
    assert not result.persistent
    assert not called


@pytest.mark.asyncio
async def test_postgresql_signal_receipt_is_cross_worker_idempotent():
    raw_url = os.getenv("T15_SIGNAL_OUTBOX_DATABASE_URL")
    if not raw_url:
        pytest.skip("T15_SIGNAL_OUTBOX_DATABASE_URL is required for real PostgreSQL")
    admin = create_async_engine(raw_url, pool_pre_ping=True)
    schema = f"t15_sig_{uuid4().hex[:16]}"
    tenant_id = f"t15-pg-{uuid4().hex[:20]}"
    event_key = f"search:shared-{uuid4().hex}"
    async with admin.begin() as connection:
        await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_async_engine(
        raw_url, pool_pre_ping=True,
        connect_args={"server_settings": {"search_path": schema}},
    )
    async with engine.begin() as connection:
        migration = _migration_0208()
        migration_209 = _migration_0209()
        await connection.run_sync(lambda sync: _run_migration(sync, migration.upgrade))
        await connection.run_sync(lambda sync: _run_migration(sync, migration_209.upgrade))
        exists = await connection.run_sync(
            lambda sync: inspect(sync).has_table("erp_t15_signal_outbox"))
        assert exists
    maker = async_sessionmaker(engine, expire_on_commit=False)

    async def one():
        async with maker() as session:
            await set_service_context(session)
            return await emit_persisted_t15_exception(
                session, "payment_status_unknown", request_id="t15-pg-request",
                tenant_id=tenant_id, merchant_id=tenant_id,
                dedupe_key=event_key)

    try:
        results = await asyncio.gather(*(one() for _ in range(32)))
        async with maker() as session:
            await set_service_context(session)
            rows = (await session.scalars(select(T15SignalOutbox).where(
                T15SignalOutbox.tenant_id == tenant_id))).all()
            assert len(rows) == 1
            assert rows[0].dispatch_state == "pending"
        assert sum(result.persistent and not result.duplicate for result in results) == 1
        assert sum(result.persistent and result.duplicate for result in results) == 31
    finally:
        async with maker() as session:
            await set_service_context(session)
            await session.execute(delete(T15SignalOutbox).where(
                T15SignalOutbox.tenant_id == tenant_id))
            await session.commit()
        await engine.dispose()
        async with admin.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await admin.dispose()


@pytest.mark.asyncio
async def test_postgresql_erp_owner_session_isolated_from_caller_schema(monkeypatch):
    raw_url = os.getenv("T15_SIGNAL_OUTBOX_DATABASE_URL")
    if not raw_url:
        pytest.skip("T15_SIGNAL_OUTBOX_DATABASE_URL is required for real PostgreSQL")
    admin = create_async_engine(raw_url, pool_pre_ping=True)
    owner_schema = f"t15_owner_{uuid4().hex[:16]}"
    caller_schema = f"t15_caller_{uuid4().hex[:16]}"
    tenant_id = f"t15-owner-{uuid4().hex[:20]}"
    async with admin.begin() as connection:
        await connection.execute(text(f'CREATE SCHEMA "{owner_schema}"'))
        await connection.execute(text(f'CREATE SCHEMA "{caller_schema}"'))
    owner_engine = create_async_engine(
        raw_url, pool_pre_ping=True,
        connect_args={"server_settings": {"search_path": owner_schema}},
    )
    caller_engine = create_async_engine(
        raw_url, pool_pre_ping=True,
        connect_args={"server_settings": {"search_path": caller_schema}},
    )
    owner_maker = async_sessionmaker(owner_engine, expire_on_commit=False)
    caller_maker = async_sessionmaker(caller_engine, expire_on_commit=False)
    try:
        async with owner_engine.begin() as connection:
            migration = _migration_0208()
            migration_209 = _migration_0209()
            await connection.run_sync(lambda sync: _run_migration(sync, migration.upgrade))
            await connection.run_sync(lambda sync: _run_migration(sync, migration_209.upgrade))

        @asynccontextmanager
        async def owner(_db_name, claimed_tenant):
            assert claimed_tenant == tenant_id
            async with owner_maker() as session:
                await set_tenant_context(session, claimed_tenant)
                yield session

        monkeypatch.setattr(signals, "tenant_session_for", owner)

        async def one(index):
            async with caller_maker() as caller:
                return await emit_persisted_t15_exception(
                    caller, "payment_status_unknown",
                    tenant_id=tenant_id, trusted_tenant_id=tenant_id,
                    source_db=ERP, request_id=f"owner-request-{index}",
                    dedupe_key="owner-schema-shared-event")

        results = await asyncio.gather(*(one(index) for index in range(8)))
        async with owner_maker() as owner_session:
            rows = (await owner_session.scalars(select(T15SignalOutbox))).all()
            assert len(rows) == 1
            assert rows[0].tenant_id == tenant_id
            assert rows[0].dispatch_state == "pending"
        assert sum(result.persistent and not result.duplicate
                   for result in results) == 1
        assert sum(result.persistent and result.duplicate
                   for result in results) == 7
    finally:
        await caller_engine.dispose()
        await owner_engine.dispose()
        async with admin.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA "{caller_schema}" CASCADE'))
            await connection.execute(text(f'DROP SCHEMA "{owner_schema}" CASCADE'))
        await admin.dispose()
