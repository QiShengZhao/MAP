"""Dispatcher contract plus real PostgreSQL worker-safety coverage."""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from thor_platform.observability.t15_signal_dispatcher import (
    T15DispatchConfig,
    T15SignalDispatcher,
    _backoff_seconds,
)
from thor_platform.observability.t15_signal_worker import (
    T15AdapterUnavailable,
    run_t15_worker,
)
from thor_platform.observability.t15_signal_outbox import T15SignalOutbox


class RecordingTestAdapter:
    adapter_name = "test-recording-adapter"
    environment = "test"
    is_test_adapter = True

    def __init__(self, *, fail=False):
        self.fail = fail
        self.ids: list[str] = []
        self._lock = asyncio.Lock()

    async def dispatch(self, row, *, idempotency_key):
        await asyncio.sleep(0)
        assert idempotency_key == row.event_digest
        async with self._lock:
            self.ids.append(row.id)
        if self.fail:
            raise RuntimeError("test adapter failure")


class UnmarkedTestAdapter:
    adapter_name = "unmarked"
    environment = "test"

    async def dispatch(self, row):
        return None


async def _create_row(session, *, tenant: str, key: str, state="pending"):
    row = T15SignalOutbox(
        tenant_id=tenant, signal_kind="search_error", operation="search",
        event_key=key, error_code="search_error", payload={"test": True},
        event_digest=__import__("hashlib").sha256(key.encode()).hexdigest(),
        request_id="dispatcher-test", correlation_id="dispatcher-test",
        dispatch_state=state,
    )
    session.add(row)
    await session.commit()
    return row.id


@pytest.mark.asyncio
async def test_missing_adapter_fails_closed_and_test_adapter_must_be_marked(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'closed.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(T15SignalOutbox.__table__.create)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as session:
        row_id = await _create_row(session, tenant="tenant-closed", key="closed")
        result = await T15SignalDispatcher().dispatch_batch(session)
        row = await session.get(T15SignalOutbox, row_id)
        assert result.adapter_missing is True
        assert row.dispatch_state == "pending"
        assert row.attempts == 0
    with pytest.raises(ValueError, match="is_test_adapter"):
        T15SignalDispatcher(UnmarkedTestAdapter())
    await engine.dispose()


@pytest.mark.asyncio
async def test_sqlite_begin_immediate_prevents_duplicate_dispatch(tmp_path):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'concurrency.db'}",
        connect_args={"timeout": 30},
    )
    async with engine.begin() as connection:
        await connection.run_sync(T15SignalOutbox.__table__.create)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as session:
        await _create_row(session, tenant="tenant-sqlite", key="same")
    adapter = RecordingTestAdapter()
    dispatcher = T15SignalDispatcher(adapter, config=T15DispatchConfig(batch_size=1))

    async def one():
        async with maker() as session:
            return await dispatcher.dispatch_batch(session)

    results = await asyncio.gather(one(), one())
    async with maker() as session:
        row = (await session.scalars(select(T15SignalOutbox))).one()
        assert row.dispatch_state == "dispatched"
        assert row.attempts == 1
    assert len(adapter.ids) == 1
    assert sum(result.dispatched for result in results) == 1
    await engine.dispose()


@pytest.mark.asyncio
async def test_sqlite_failure_retries_then_becomes_dead(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'retry.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(T15SignalOutbox.__table__.create)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as session:
        row_id = await _create_row(session, tenant="tenant-retry", key="retry")
    dispatcher = T15SignalDispatcher(
        RecordingTestAdapter(fail=True),
        config=T15DispatchConfig(
            max_attempts=2, base_backoff_seconds=0, max_backoff_seconds=0),
    )
    async with maker() as session:
        first = await dispatcher.dispatch_batch(session)
        second = await dispatcher.dispatch_batch(session)
        row = await session.get(T15SignalOutbox, row_id)
        assert first.retried == 1
        assert second.dead == 1
        assert row.dispatch_state == "dead"
        assert row.attempts == 2
        assert "adapter_error" in row.last_error
        assert "test adapter failure" not in row.last_error
    await engine.dispose()


@pytest.mark.asyncio
async def test_dispatcher_timeout_passes_digest_and_schedules_retry(tmp_path):
    class SlowAdapter(RecordingTestAdapter):
        async def dispatch(self, row, *, idempotency_key):
            assert idempotency_key == row.event_digest
            await asyncio.sleep(0.05)

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'timeout.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(T15SignalOutbox.__table__.create)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as session:
        row_id = await _create_row(session, tenant="tenant-timeout", key="timeout")
        result = await T15SignalDispatcher(
            SlowAdapter(),
            config=T15DispatchConfig(
                lease_seconds=1, adapter_timeout_seconds=0.01,
                base_backoff_seconds=0, max_backoff_seconds=0),
        ).dispatch_batch(session)
        row = await session.get(T15SignalOutbox, row_id)
        assert result.retried == 1
        assert row.dispatch_state == "pending"
        assert "TimeoutError" in row.last_error
    await engine.dispose()


@pytest.mark.asyncio
async def test_dispatcher_repairs_processing_without_locked_at(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'invalid.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(T15SignalOutbox.__table__.create)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    adapter = RecordingTestAdapter()
    async with maker() as session:
        row_id = await _create_row(
            session, tenant="tenant-invalid", key="invalid", state="processing")
        result = await T15SignalDispatcher(
            adapter, config=T15DispatchConfig(lease_seconds=1,
                                               adapter_timeout_seconds=0.2)
        ).dispatch_batch(session)
        row = await session.get(T15SignalOutbox, row_id)
        assert result.dispatched == 1
        assert row.dispatch_state == "dispatched"
        assert row.attempts == 1
    await engine.dispose()


@pytest.mark.asyncio
async def test_dispatcher_refuses_dirty_caller_transaction_without_rollback(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'dirty.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(T15SignalOutbox.__table__.create)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as session:
        await _create_row(session, tenant="tenant-dirty", key="dirty")
        await session.execute(select(T15SignalOutbox.id))
        assert session.in_transaction()
        with pytest.raises(RuntimeError, match="dedicated clean session"):
            await T15SignalDispatcher(RecordingTestAdapter()).dispatch_batch(session)
        assert session.in_transaction()
        await session.rollback()
    await engine.dispose()


def test_dispatcher_rejects_unknown_dialect_and_has_bounded_deterministic_jitter():
    class Bind:
        class dialect:
            name = "mysql"
    class FakeSession:
        def in_transaction(self):
            return False
        def get_bind(self):
            return Bind()
    with pytest.raises(RuntimeError, match="does not support"):
        T15SignalDispatcher._ensure_clean_supported_session(FakeSession())
    config = T15DispatchConfig(
        base_backoff_seconds=1, max_backoff_seconds=5,
        retry_jitter_seconds=0.5)
    first = _backoff_seconds(config, 2, "digest-a")
    assert first == _backoff_seconds(config, 2, "digest-a")
    assert 2 <= first <= 2.5


@pytest.mark.asyncio
async def test_long_running_worker_without_adapter_is_unhealthy():
    with pytest.raises(T15AdapterUnavailable, match="requires an explicit"):
        await run_t15_worker(lambda: None, adapter=None, interval_seconds=1)


@pytest.mark.asyncio
async def test_postgresql_two_workers_retry_and_lease_recovery():
    raw_url = os.getenv("T15_SIGNAL_OUTBOX_DATABASE_URL")
    if not raw_url:
        pytest.skip("T15_SIGNAL_OUTBOX_DATABASE_URL is required for real PostgreSQL")
    admin = create_async_engine(raw_url, pool_pre_ping=True)
    schema = f"t15_disp_{uuid4().hex[:16]}"
    awaitable_schema = schema
    async with admin.begin() as connection:
        await connection.exec_driver_sql(f'CREATE SCHEMA "{awaitable_schema}"')
    engine = create_async_engine(
        raw_url, pool_pre_ping=True,
        connect_args={"server_settings": {"search_path": schema}},
    )
    try:
        async with engine.begin() as connection:
            await connection.run_sync(T15SignalOutbox.__table__.create)
        maker = async_sessionmaker(engine, expire_on_commit=False)
        async with maker() as session:
            row_id = await _create_row(session, tenant="tenant-pg", key="same")
        adapter = RecordingTestAdapter()
        config = T15DispatchConfig(batch_size=1, lease_seconds=60)

        async def one():
            async with maker() as session:
                return await T15SignalDispatcher(adapter, config=config).dispatch_batch(session)

        results = await asyncio.gather(one(), one())
        async with maker() as session:
            row = await session.get(T15SignalOutbox, row_id)
            assert row.dispatch_state == "dispatched"
            assert row.attempts == 1
        assert len(adapter.ids) == 1
        assert sum(result.dispatched for result in results) == 1

        async with maker() as session:
            retry_id = await _create_row(session, tenant="tenant-pg", key="retry")
        failing = T15SignalDispatcher(
            RecordingTestAdapter(fail=True),
            config=T15DispatchConfig(max_attempts=2, base_backoff_seconds=0,
                                     max_backoff_seconds=0),
        )
        async with maker() as session:
            assert (await failing.dispatch_batch(session)).retried == 1
            assert (await failing.dispatch_batch(session)).dead == 1
            retry_row = await session.get(T15SignalOutbox, retry_id)
            assert retry_row.dispatch_state == "dead"
            assert retry_row.attempts == 2

        async with maker() as session:
            lease_id = await _create_row(session, tenant="tenant-pg", key="lease",
                                          state="processing")
            lease = await session.get(T15SignalOutbox, lease_id)
            lease.locked_at = datetime.utcnow() - timedelta(seconds=600)
            await session.commit()
        recovered = RecordingTestAdapter()
        async with maker() as session:
            assert (await T15SignalDispatcher(
                recovered, config=T15DispatchConfig(
                    lease_seconds=1, adapter_timeout_seconds=0.2)
            ).dispatch_batch(session)).dispatched == 1
    finally:
        await engine.dispose()
        async with admin.begin() as connection:
            await connection.exec_driver_sql(f'DROP SCHEMA "{schema}" CASCADE')
        await admin.dispose()
