"""Native ERP HTTP + private PostgreSQL, reusing the parent's live_commerce.

Fixture contract (no Mock/ASGI/fake upstream or schema creation here):
  env=dict; urls={erp: loopback HTTP base URL}; directory=private cluster path;
  admin_urls={thor: async PG URL, erp: async PG URL, optional agent_control: URL}.
The fixture must apply owner migrations and provision registered_connector_owner_env()
in ERP BEFORE uvicorn starts. The test seeds only the private Thor registry,
produces signals over ERP HTTP, and reads owner SQL for publication/idempotency
evidence. No Commerce Python implementation is imported into the Thor process.
"""
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import json
from urllib.parse import urlsplit

import httpx
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from thor.connectors.bridge import RegisteredSignalBridge
from thor.connectors.contracts import OBSERVE, DELIVER
from thor.connectors.registry import ConnectorUnavailable
from thor.control_plane.transport import EnvSecretResolver
from thor.core.db import reset_context, set_tenant_context
from thor.domain.agent_control_models import Application, Capability, Connector, DataSource, AccessPolicy, AgentBinding
from thor.domain.connector_models import ConnectorCheckpoint, SignalObservation
from integration.six_blocks.live_fixture import live_commerce  # noqa: F401 -- reuse, never duplicate
from integration.six_blocks.wiring import (TENANT, APPLICATION, SCOPE,
    SIGNAL_CONNECTOR, OUTCOME_CONNECTOR, SIGNAL_SOURCE, OUTCOME_SOURCE,
    registered_connector_owner_env)


def _pg_engine(url):
    parsed = make_url(url)
    assert parsed.get_backend_name() == "postgresql", "real PostgreSQL is required"
    assert parsed.host in {"localhost", "127.0.0.1", "::1"}, "only fixture-private loopback PostgreSQL is authorized"
    assert parsed.database.startswith("six_real_") and parsed.port != 5432, "only the disposable fixture cluster is authorized"
    return create_async_engine(parsed.set(drivername="postgresql+asyncpg"), poolclass=NullPool)


def _sessions(engine):
    factory = async_sessionmaker(engine, expire_on_commit=False)
    @asynccontextmanager
    async def scoped():
        async with factory() as db:
            await set_tenant_context(db, TENANT)
            try:
                yield db
            finally:
                await reset_context(db)
    return scoped


async def _seed_registry(sessions, endpoint):
    async with sessions() as db:
        db.add(Application(**SCOPE, name=APPLICATION, version="1.0.0", contract_version="1.0.0"))
        await db.flush()
        for operation, connector_id, source_id, secret_ref in (
            (OBSERVE, SIGNAL_CONNECTOR, SIGNAL_SOURCE, "env://THOR_REAL_SIGNAL_CONNECTOR_TOKEN"),
            (DELIVER, OUTCOME_CONNECTOR, OUTCOME_SOURCE, "env://THOR_REAL_OUTCOME_CONNECTOR_TOKEN")):
            scope = {"tenant_id": TENANT, "env": "sim"}
            db.add(Connector(**scope, connector_id=connector_id, version="1.0.0",
                protocol="http_api", endpoint=endpoint, secret_ref=secret_ref))
            await db.flush()
            db.add_all([
                DataSource(**scope, source_id=source_id, version="1.0.0", connector_id=connector_id,
                    protocol="http_api", endpoint=endpoint, data_classification="internal",
                    access_mode="read_only" if operation == OBSERVE else "read_write",
                    schema_allowlist=["signals.v1" if operation == OBSERVE else "outcomes.v1"]),
                Capability(**SCOPE, name=operation, version="1.0.0", operation_scope=[operation],
                    access="read" if operation == OBSERVE else "write", risk_level="low",
                    idempotency_key="" if operation == OBSERVE else "decision_id"),
                AccessPolicy(**SCOPE, policy_id=f"{connector_id}-policy", version="1.0.0", effect="allow",
                    operation_scope=[operation], resource_scope=[f"connector_id:{connector_id}",
                        f"data_source_id:{source_id}", f"endpoint:{endpoint}", f"operation:{operation}"]),
            ])
            await db.flush()
            db.add(AgentBinding(**SCOPE, binding_id=f"{connector_id}-binding", version="1.0.0",
                capability_name=operation, capability_version="1.0.0", data_source_id=source_id,
                policy_id=f"{connector_id}-policy", operation_scope=[operation],
                expires_at=datetime.now(timezone.utc) + timedelta(days=1)))
        await db.commit()


@pytest.mark.asyncio
async def test_registered_signal_real_http_pg_round_trip_restart_replay_and_outcome_idempotency(live_commerce, monkeypatch):
    assert live_commerce["postgres_backend"] in {"native", "docker"}, "private real PostgreSQL fixture required"
    assert 150000 <= int(live_commerce["postgres_version"]) < 170000
    owner_env = live_commerce["env"]
    assert "COMMERCE_SIGNAL_REAL_HTTP_TOKEN" in owner_env and "COMMERCE_OUTCOME_REAL_HTTP_TOKEN" in owner_env, (
        "parent must provision registered_connector_owner_env(random_signal_secret, random_outcome_secret) before ERP startup")
    signal_token, outcome_token = owner_env["COMMERCE_SIGNAL_REAL_HTTP_TOKEN"], owner_env["COMMERCE_OUTCOME_REAL_HTTP_TOKEN"]
    for name, expected in registered_connector_owner_env(signal_token, outcome_token).items():
        if name.endswith(("_CONNECTORS", "_PROVENANCE")):
            assert json.loads(owner_env.get(name, "{}")) == json.loads(expected), f"fixture must provision {name} before ERP startup"
        else:
            assert owner_env.get(name) == expected, f"fixture must provision {name} before ERP startup"
    base_url = live_commerce["urls"]["erp"].rstrip("/")
    assert urlsplit(base_url).hostname in {"localhost", "127.0.0.1", "::1"}
    database_urls = live_commerce["admin_urls"]
    # Explicit Thor-only logical sessions: the fixture's Thor schema contains
    # agent_control tables. No Commerce DB/ORM/config is imported or shared.
    selected = [database_urls.get("agent_control", database_urls["thor"]), database_urls["thor"], database_urls["erp"]]
    assert make_url(selected[1]).database != make_url(selected[2]).database, "Thor and ERP must use distinct physical databases"
    control_engine, state_engine, erp_engine = map(_pg_engine, selected)
    engines = [control_engine, state_engine, erp_engine]
    control, state, erp = map(_sessions, engines)
    monkeypatch.setenv("THOR_REAL_SIGNAL_CONNECTOR_TOKEN", signal_token)
    monkeypatch.setenv("THOR_REAL_OUTCOME_CONNECTOR_TOKEN", outcome_token)
    endpoint = f"{base_url}/internal/erp/events"
    try:
        # Parent migrations are authoritative: deliberately no create_all/DDL.
        await _seed_registry(control, endpoint)
        async with httpx.AsyncClient(timeout=10, trust_env=False, follow_redirects=False) as client:
            for product, old, new in (("connector-real-product-a", 100, 200), ("connector-real-product-b", 200, 300)):
                response = await client.post(f"{endpoint}/price-changed", headers={
                    "X-Internal-Token": owner_env["COMMERCE_INTERNAL_TOKEN"]}, json={
                    "tenant_id": TENANT, "product_id": product, "old_cents": old, "new_cents": new,
                    "currency": "USD", "source": "registered-real-http"})
                assert response.status_code == 200, response.text
                assert response.json()["enqueued"] is True
        # Real Redis publishing must advance the owner outbox, not a test UPDATE.
        import asyncio
        deadline = asyncio.get_running_loop().time() + 30
        rows = []
        while asyncio.get_running_loop().time() < deadline:
            async with erp() as db:
                rows = (await db.execute(text("SELECT id, status, payload, published_at FROM erp_outbox_events "
                    "WHERE tenant_id=:tenant AND event_type='price.changed' ORDER BY published_at, id"),
                    {"tenant": TENANT})).mappings().all()
            if len(rows) == 2 and all(row["status"] == "published" and row["published_at"] for row in rows):
                break
            await asyncio.sleep(0.2)
        assert len(rows) == 2 and all(row["status"] == "published" for row in rows), "real ERP/Redis outbox never published"
        assert all(row["payload"]["signal_provenance"] == {**SCOPE, "schema_version": 1} for row in rows)
        bridge = RegisteredSignalBridge(registry_sessions=control, state_sessions=state,
                                        secret_resolver=EnvSecretResolver(), page_size=1)
        assert [scope.model_dump() for scope in await bridge.registered_scopes(env="sim")] == [SCOPE]
        assert await bridge.poll(**SCOPE) == 2
        async with state() as db:
            assert await db.scalar(select(func.count()).select_from(SignalObservation).where(
                SignalObservation.tenant_id == TENANT)) == 2
            checkpoint = await db.scalar(select(ConnectorCheckpoint).where(ConnectorCheckpoint.tenant_id == TENANT))
            assert checkpoint.event_id == rows[-1]["id"]
            assert checkpoint.caught_up_at is not None
        await state_engine.dispose()
        state_engine = _pg_engine(database_urls["thor"])
        engines.append(state_engine)
        state = _sessions(state_engine)
        restarted = RegisteredSignalBridge(registry_sessions=control, state_sessions=state,
                                           secret_resolver=EnvSecretResolver(), page_size=1)
        assert await restarted.poll(**SCOPE) == 0
        assert (await restarted.signals(**SCOPE))["commerce.pricing.change_count"] == 2
        async with state() as db:
            checkpoint = await db.scalar(select(ConnectorCheckpoint).where(ConnectorCheckpoint.tenant_id == TENANT))
            checkpoint.published_at, checkpoint.event_id, checkpoint.caught_up_at = None, "", None
            await db.commit()
        assert await restarted.poll(**SCOPE) == 0  # authoritative replay, no duplicate observations
        async with state() as db:
            assert await db.scalar(select(func.count()).select_from(SignalObservation).where(
                SignalObservation.tenant_id == TENANT)) == 2
        decision_id = "00000000-0000-4000-8000-000000000922"
        payload = {"decision_id": decision_id, "window": "primary", "verdict": "hit",
            "observed_delta": 2.0, "baseline_value": 0.0, "feeds_rsi": True, "env": "sim", "tenant_id": TENANT,
            "domain": "commerce", "playbook_id": "real-http", "observed_signal": "commerce.pricing.change_count",
            "confounded_reason": "", "settled_at": datetime.now(timezone.utc).isoformat()}
        key = f"decision.settled:{decision_id}:primary"
        for _ in range(2):
            assert await restarted.deliver_outcome(**SCOPE, decision_id=decision_id, idempotency_key=key, payload=payload)
        # Also verify the exact receiver acknowledgement survives an identical retry.
        headers = {"X-Connector-Id": OUTCOME_CONNECTOR, "X-Connector-Token": outcome_token,
            "X-Tenant-Id": TENANT, "X-Environment": "sim", "X-Application-Id": APPLICATION,
            "X-Connector-Schema": "1", "Idempotency-Key": key}
        envelope = {"tenant_id": TENANT, "decision_id": decision_id, "idempotency_key": key, "payload": payload}
        async with httpx.AsyncClient(timeout=10, trust_env=False, follow_redirects=False) as client:
            responses = [await client.post(f"{endpoint}/decision-settled", headers=headers, json=envelope) for _ in range(2)]
            assert all(response.status_code == 200 for response in responses), [r.text for r in responses]
            assert responses[0].json() == responses[1].json()
            changed = await client.post(f"{endpoint}/decision-settled", headers=headers,
                json={**envelope, "payload": {**payload, "observed_delta": 99}})
            assert changed.status_code == 409, changed.text
            denied = await client.post(f"{endpoint}/decision-settled", json=envelope,
                                      headers={"X-Internal-Token": owner_env["COMMERCE_INTERNAL_TOKEN"]})
            assert denied.status_code == 401, denied.text
        with pytest.raises(ConnectorUnavailable):
            await restarted.deliver_outcome(**{**SCOPE, "application_id": "unregistered"},
                decision_id=decision_id, idempotency_key=key, payload=payload)
        async with erp() as db:
            outcomes = (await db.execute(text("SELECT id, payload FROM erp_outbox_events "
                "WHERE tenant_id=:tenant AND idempotency_key=:key"), {"tenant": TENANT, "key": key})).mappings().all()
        assert len(outcomes) == 1
        assert outcomes[0]["id"] == responses[0].json()["event_id"]
        assert outcomes[0]["payload"]["outcome_provenance"] == {**SCOPE, "schema_version": 1}
        assert outcomes[0]["payload"]["observed_delta"] == 2.0
    finally:
        for engine in engines:
            await engine.dispose()
