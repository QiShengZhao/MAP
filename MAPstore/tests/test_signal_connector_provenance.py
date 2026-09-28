"""Only new ERP events get provenance from an explicit validated owner map."""
import json
import ast
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from MAPstore.backend.domain.erp_models import ErpOutboxEvent
from MAPstore.services.shop_erp import events

SCOPE = {"tenant_id": "t1", "env": "prod", "application_id": "shop-a", "schema_version": 1}


@pytest.mark.parametrize("role", ["erp", "shop-erp"])
def test_signal_owner_native_erp_role_never_loads_legacy_agent_dispatch(monkeypatch, role):
    monkeypatch.setattr(events.settings, "SERVICE_ROLE", role)
    assert events._agent_dispatch_enabled() is False


@pytest.fixture
async def owner(tmp_path, monkeypatch):
    monkeypatch.delenv("COMMERCE_SIGNAL_PROVENANCE", raising=False)
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'provenance.sqlite'}")
    async with engine.begin() as db:
        await db.run_sync(ErpOutboxEvent.__table__.create)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    yield sessions, monkeypatch
    await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,payload", [("order.cancelled", {"order_id": "o1"}),
    ("order.refunded", {"order_id": "o1", "refunded_cents": 15}), ("price.changed", {"product_id": "p1"})])
async def test_signal_producer_stamps_supported_new_events_without_mutating_caller(owner, kind, payload):
    sessions, monkeypatch = owner
    monkeypatch.setenv("COMMERCE_SIGNAL_PROVENANCE", json.dumps({"t1": SCOPE}))
    async with sessions() as db:
        row = await events.enqueue_event(db, tenant_id="t1", event_type=kind, idempotency_key="k1", payload=payload)
        await db.commit()
        assert row.payload["signal_provenance"] == SCOPE
        assert "signal_provenance" not in payload


@pytest.mark.asyncio
async def test_signal_producer_missing_mapping_does_not_infer_or_trust_caller_scope(owner):
    sessions, monkeypatch = owner
    monkeypatch.setenv("COMMERCE_SIGNAL_PROVENANCE", json.dumps({"t2": {**SCOPE, "tenant_id": "t2"}}))
    async with sessions() as db:
        row = await events.enqueue_event(db, tenant_id="t1", event_type="order.cancelled", idempotency_key="k1",
            payload={"order_id": "o1", "signal_provenance": SCOPE})
        await db.commit()
        assert "signal_provenance" not in row.payload


@pytest.mark.asyncio
async def test_signal_producer_replay_does_not_relabel_historical_unstamped_rows(owner):
    sessions, monkeypatch = owner
    async with sessions() as db:
        row = await events.enqueue_event(db, tenant_id="t1", event_type="order.cancelled", idempotency_key="k1",
            payload={"order_id": "o1"})
        await db.commit()
        event_id = row.id
    monkeypatch.setenv("COMMERCE_SIGNAL_PROVENANCE", json.dumps({"t1": SCOPE}))
    async with sessions() as db:
        row = await events.enqueue_event(db, tenant_id="t1", event_type="order.cancelled", idempotency_key="k1",
            payload={"order_id": "o1"})
        await db.commit()
        assert row.id == event_id
        assert row.payload == {"order_id": "o1"}
        assert await db.scalar(select(func.count()).select_from(ErpOutboxEvent)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("mapping", ["not-json", "[]", '{"t1": {}, "t1": {}}',
    json.dumps({"t1": {**SCOPE, "tenant_id": "t2"}}),
    json.dumps({"t1": {**SCOPE, "env": "staging"}}),
    json.dumps({"t1": {**SCOPE, "schema_version": True}}),
    json.dumps({"t2": {**SCOPE, "tenant_id": "t2", "application_id": ""}})])
async def test_signal_producer_validates_opted_in_entire_mapping_before_any_insert(owner, mapping):
    sessions, monkeypatch = owner
    monkeypatch.setenv("COMMERCE_SIGNAL_PROVENANCE", mapping)
    async with sessions() as db:
        with pytest.raises(ValueError, match="signal provenance"):
            await events.enqueue_event(db, tenant_id="t1", event_type="order.cancelled", idempotency_key="k1",
                payload={"order_id": "o1"})
        assert await db.scalar(select(func.count()).select_from(ErpOutboxEvent)) == 0


@pytest.mark.asyncio
async def test_signal_producer_allows_validated_injected_owner_mapper(owner):
    sessions, _ = owner
    assert hasattr(events, "load_signal_provenance_mapper"), "validated injectable mapper missing"
    mapper = events.load_signal_provenance_mapper({"t1": SCOPE})
    async with sessions() as db:
        row = await events.enqueue_event(db, tenant_id="t1", event_type="order.cancelled", idempotency_key="k1",
            payload={"order_id": "o1"}, signal_provenance_mapper=mapper)
        await db.commit()
        assert row.payload["signal_provenance"] == SCOPE
        with pytest.raises(ValueError, match="signal provenance"):
            await events.enqueue_event(db, tenant_id="t1", event_type="order.cancelled", idempotency_key="bad",
                payload={"order_id": "o1"}, signal_provenance_mapper=lambda tenant: {**SCOPE, "tenant_id": "t2"})


@pytest.mark.asyncio
async def test_signal_producer_leaves_unrelated_events_unchanged(owner):
    sessions, monkeypatch = owner
    monkeypatch.setenv("COMMERCE_SIGNAL_PROVENANCE", "invalid-opted-in-map")
    payload = {"arbitrary": "business-value"}
    async with sessions() as db:
        row = await events.enqueue_event(db, tenant_id="t1", event_type="other.event", idempotency_key="k1", payload=payload)
        await db.commit()
        assert row.payload == payload


@pytest.mark.asyncio
async def test_signal_owner_validates_opted_in_mapping_before_starting_workers(monkeypatch):
    # Compile only the exact lifespan body: no production imports/startup IO.
    from fastapi import FastAPI
    source = (Path(__file__).resolve().parents[1] / "services/shop_erp/main.py").read_text()
    fn = next(node for node in ast.parse(source).body if isinstance(node, ast.AsyncFunctionDef) and node.name == "lifespan")
    fn.decorator_list = []
    namespace = {"FastAPI": FastAPI, "load_signal_provenance_mapper": getattr(events, "load_signal_provenance_mapper", None)}
    def startup_forbidden(*args, **kwargs):
        pytest.fail("invalid opted-in mapping must fail before any tracing/worker/registry IO")
    namespace["setup_tracing"] = startup_forbidden
    exec(compile(ast.Module(body=[fn], type_ignores=[]), "erp-lifespan-hook", "exec"), namespace)
    monkeypatch.setenv("COMMERCE_SIGNAL_PROVENANCE", "invalid-map")
    with pytest.raises(ValueError, match="signal provenance"):
        async with asynccontextmanager(namespace["lifespan"])(FastAPI()):
            pytest.fail("invalid mapping cannot start ERP")
