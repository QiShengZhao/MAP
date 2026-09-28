from MAPstore.core.t15_signals import (
    T15ExceptionEmitter,
    emit_persisted_t15_exception,
    emit_t15_exception,
    t15_emitter_scope,
)


def test_commerce_t15_emitter_scopes_are_isolated_and_deduplicated():
    emitter = T15ExceptionEmitter(dedupe_max_entries=8, dedupe_ttl_seconds=30)
    with t15_emitter_scope(emitter):
        first = emit_t15_exception(
            "storefront_publish_conflict", request_id="req-1",
            dedupe_key="tenant:publish:1")
        duplicate = emit_t15_exception(
            "storefront_publish_conflict", request_id="req-2",
            dedupe_key="tenant:publish:1")

    assert first.signal.operation == "storefront_publish"
    assert first.signal.error_code == "storefront_publish_conflict"
    assert first.duplicate is False
    assert duplicate.duplicate is True


def test_commerce_t15_emitter_rejects_unregistered_signal_kind():
    import pytest
    from MAPstore.core.t15_signals import T15SignalError

    with pytest.raises(T15SignalError):
        T15ExceptionEmitter().emit("arbitrary-user-input")


def test_persisted_t15_signal_requires_matching_trusted_tenant(monkeypatch):
    import asyncio
    from contextlib import asynccontextmanager

    opened = []

    @asynccontextmanager
    async def owner_session(db_name, tenant_id):
        opened.append((db_name, tenant_id))
        yield object()

    monkeypatch.setattr("MAPstore.core.t15_signals.tenant_session_for", owner_session)
    result = asyncio.run(emit_persisted_t15_exception(
        None, "search_error", tenant_id="tenant-a", source_db="catalog",
        trusted_tenant_id="tenant-b"))

    assert result.persistent is False
    assert opened == []


def test_persisted_t15_signal_uses_commerce_erp_outbox_idempotently(monkeypatch):
    import asyncio
    from contextlib import asynccontextmanager

    from sqlalchemy import func, select
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from MAPstore.backend.domain.t15_signal_outbox import T15SignalOutbox
    from MAPstore.core import t15_signals

    async def run():
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with engine.begin() as connection:
            await connection.run_sync(T15SignalOutbox.__table__.create)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        opened = []

        @asynccontextmanager
        async def erp_owner(db_name, tenant_id):
            opened.append((db_name, tenant_id))
            async with factory() as session:
                yield session

        monkeypatch.setattr(t15_signals, "tenant_session_for", erp_owner)
        first = await emit_persisted_t15_exception(
            None, "search_error", request_id="req-1", tenant_id="tenant-a",
            dedupe_key="search:tenant-a:query-1", source_db="catalog",
            trusted_tenant_id="tenant-a")
        second = await emit_persisted_t15_exception(
            None, "search_error", request_id="req-2", tenant_id="tenant-a",
            dedupe_key="search:tenant-a:query-1", source_db="catalog",
            trusted_tenant_id="tenant-a")

        async with factory() as session:
            count = await session.scalar(select(func.count()).select_from(
                T15SignalOutbox))
        await engine.dispose()
        return first, second, count, opened

    first, second, count, opened = asyncio.run(run())
    assert first.persistent is True
    assert second.persistent is True and second.duplicate is True
    assert count == 1
    assert opened == [("erp", "tenant-a"), ("erp", "tenant-a")]
