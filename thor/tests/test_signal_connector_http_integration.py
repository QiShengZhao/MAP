"""Actual owner ASGI HTTP/SQLite round trip without cross-app Python imports."""
import asyncio
import base64
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from thor.connectors import bridge as bridge_module
from thor.domain.connector_models import ConnectorCheckpoint, SignalObservation
from thor.domain.agent_control_models import Application, Capability, Connector, DataSource, AccessPolicy, AgentBinding
from thor.tests.test_registered_signal_connector import seed, TOKEN, OP, DELIVER

ENDPOINT = "https://erp.owner.test/internal/erp/events"
SCOPE = {"tenant_id": "t1", "env": "prod", "application_id": "shop-a"}
OUTCOME_TOKEN = "independent-owner-outcome-http-test-secret-at-least32"


class OwnerASGITransport(httpx.AsyncBaseTransport):
    def __init__(self, process):
        self.process = process
        self.lock = asyncio.Lock()
        self.requests = []
        self.responses = []

    async def exchange(self, message):
        async with self.lock:
            self.process.stdin.write(json.dumps(message).encode() + b"\n")
            await self.process.stdin.drain()
            line = await asyncio.wait_for(self.process.stdout.readline(), timeout=10)
            assert line, "isolated ERP ASGI owner stopped"
            return json.loads(line)

    async def handle_async_request(self, request):
        content = await request.aread()
        self.requests.append((request.url.path, dict(request.headers)))
        result = await self.exchange({"method": request.method, "url": str(request.url),
            "headers": list(request.headers.multi_items()), "body": base64.b64encode(content).decode()})
        self.responses.append((result["status"], base64.b64decode(result["body"]).decode()))
        return httpx.Response(result["status"], headers=result["headers"],
                              content=base64.b64decode(result["body"]))


@pytest.fixture
async def runtime(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'thor-http.sqlite'}")
    async with engine.begin() as conn:
        for model in (Application, Capability, Connector, DataSource, AccessPolicy, AgentBinding,
                      ConnectorCheckpoint, SignalObservation):
            await conn.run_sync(model.__table__.create)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    signal_suffix = await seed(sessions, endpoint=ENDPOINT)
    outcome_suffix = await seed(sessions, endpoint=ENDPOINT, operation=DELIVER)
    async with sessions() as db:
        connector = await db.scalar(select(Connector).where(Connector.connector_id == f"connector-{outcome_suffix}"))
        connector.secret_ref = "env://THOR_OUTCOME_HTTP_TEST_TOKEN"
        await db.commit()
    monkeypatch.setenv("THOR_SIGNAL_TEST_TOKEN", TOKEN)
    monkeypatch.setenv("THOR_OUTCOME_HTTP_TEST_TOKEN", OUTCOME_TOKEN)
    owner_env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2]),
        "COMMERCE_SIGNAL_HTTP_TEST_TOKEN": TOKEN, "COMMERCE_OUTCOME_HTTP_TEST_TOKEN": OUTCOME_TOKEN,
        "COMMERCE_SIGNAL_PROVENANCE": json.dumps({"t1": {"schema_version": 1, **SCOPE}}),
        "COMMERCE_SIGNAL_CONNECTORS": json.dumps({f"connector-{signal_suffix}": {
            **SCOPE, "schema_version": 1, "source_id": f"source-{signal_suffix}",
            "secret_ref": "env://COMMERCE_SIGNAL_HTTP_TEST_TOKEN"}}),
        "COMMERCE_OUTCOME_CONNECTORS": json.dumps({f"connector-{outcome_suffix}": {
            **SCOPE, "schema_version": 1, "secret_ref": "env://COMMERCE_OUTCOME_HTTP_TEST_TOKEN"}})}
    script = Path(__file__).resolve().parents[2] / "MAPstore/tests/signal_connector_asgi_owner.py"
    process = await asyncio.create_subprocess_exec(sys.executable, "-u", str(script), str(tmp_path / "erp-owner.sqlite"),
        env=owner_env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        ready = await asyncio.wait_for(process.stdout.readline(), timeout=15)
        assert ready and json.loads(ready) == {"ready": True}, "ERP fixture failed to start"
        yield engine, sessions, OwnerASGITransport(process)
    finally:
        process.stdin.close()
        try:
            await asyncio.wait_for(process.wait(), timeout=5)
        except asyncio.TimeoutError:
            process.terminate()
            await process.wait()
        await engine.dispose()


@pytest.mark.asyncio
async def test_signal_connector_http_reads_owner_produced_events_and_replays_after_restart(runtime):
    engine, sessions, transport = runtime
    bridge = bridge_module.RegisteredSignalBridge(registry_sessions=sessions, state_sessions=sessions,
                                                 http_transport=transport, page_size=2)
    assert await bridge.poll(**SCOPE) == 4
    await engine.dispose()
    restarted = bridge_module.RegisteredSignalBridge(registry_sessions=sessions, state_sessions=sessions,
                                                    http_transport=transport, page_size=2)
    values = await restarted.signals(**SCOPE)
    assert values == {"commerce.order.refunded_cents": 250,
                      "commerce.order.cancel_count": 1, "commerce.pricing.change_count": 1}
    async with sessions() as db:
        assert await db.scalar(select(func.count()).select_from(SignalObservation)) == 4
        checkpoint = await db.scalar(select(ConnectorCheckpoint))
        checkpoint.published_at, checkpoint.event_id, checkpoint.caught_up_at = None, "", None
        await db.commit()
    assert await restarted.poll(**SCOPE) == 0
    assert all(path == "/internal/erp/events/signals/observations/v1" for path, _ in transport.requests)
    assert all("x-internal-token" not in headers and "authorization" not in headers for _, headers in transport.requests)


@pytest.mark.asyncio
async def test_signal_connector_http_real_settlement_outbox_and_owner_idempotent_retry(runtime, monkeypatch):
    engine, sessions, transport = runtime
    from thor.domain.models import AgentDecision, DecisionOutcome, DecisionOutcomeEventOutbox
    from thor.domain.metric_models import MetricSpec
    from thor.domain.guard_models import ExogenousShockRecord
    from thor.intelligence.outcome import settler
    async with engine.begin() as conn:
        for model in (AgentDecision, DecisionOutcome, DecisionOutcomeEventOutbox, MetricSpec, ExogenousShockRecord):
            await conn.run_sync(model.__table__.create)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    async with sessions() as db:
        db.add(AgentDecision(id="d1", **SCOPE, domain="commerce", status="executed",
            expected_signal="commerce.order.cancel_count", expected_direction="up", expected_min_delta=1,
            snapshot_json={"signals": {"commerce.order.cancel_count": 0}}, acted_at=now - timedelta(minutes=5)))
        await db.commit()
    bridge = bridge_module.RegisteredSignalBridge(registry_sessions=sessions, state_sessions=sessions, http_transport=transport)
    monkeypatch.setattr(bridge_module, "_bridge", bridge)
    monkeypatch.setattr(settler.db_mod, "session_for", lambda name: sessions())
    async def backfill(*args, **kwargs):
        pass  # Trajectory learning is outside this bridge; never hit a live DB.
    monkeypatch.setattr(settler, "_backfill_trajectory", backfill)
    first = settler.OutcomeSettler()
    result = await first.run_once(now=now)
    assert [(outcome.decision_id, outcome.verdict) for outcome in result.settled] == [("d1", "hit")]
    # The relay's available_at is assigned during commit, after this test's
    # settlement clock. A subsequent worker tick must actually be due.
    assert await first.deliver_pending_events(now=now + timedelta(seconds=1)) == 1, transport.responses
    async with sessions() as db:
        row = await db.scalar(select(DecisionOutcomeEventOutbox))
        assert row.status == "sent"
        payload, key = dict(row.payload), row.idempotency_key
    await engine.dispose()
    retry = bridge_module.RegisteredSignalBridge(registry_sessions=sessions, state_sessions=sessions, http_transport=transport)
    await retry.deliver_outcome(**SCOPE, decision_id="d1", idempotency_key=key, payload=payload)
    state = await transport.exchange({"inspect": True})
    assert len(state["outcomes"]) == 1
    assert state["outcomes"][0]["payload"]["outcome_provenance"] == {"schema_version": 1, **SCOPE}
    with pytest.raises(bridge_module.ConnectorUnavailable):
        await retry.deliver_outcome(**SCOPE, decision_id="d1", idempotency_key=key,
                                    payload={**payload, "observed_delta": 99})
    assert len((await transport.exchange({"inspect": True}))["outcomes"]) == 1
    delivered = [(path, headers) for path, headers in transport.requests if path.endswith("decision-settled")]
    assert len(delivered) == 3
    assert all(headers["x-connector-token"] == OUTCOME_TOKEN for _, headers in delivered)
    assert all(headers["idempotency-key"] == key for _, headers in delivered)
