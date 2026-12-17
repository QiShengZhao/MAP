"""Registered owner HTTP reads, durable observations and scoped outcomes."""
from __future__ import annotations

import importlib
import importlib.util
from contextlib import asynccontextmanager
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

NOW = datetime(2026, 9, 28, 12, tzinfo=timezone.utc)
OP = "signals.observe.v1"
DELIVER = "outcomes.deliver.v1"
TOKEN = "application-specific-connector-secret-32-bytes"


@pytest.mark.asyncio
@pytest.mark.parametrize("event_id", ["", " ", "event\nid"])
async def test_connector_does_not_acknowledge_empty_or_invalid_owner_event_id(runtime, event_id):
    module, _, _, sessions = runtime
    await seed(sessions, operation=DELIVER, endpoint="https://erp.owner.test/internal/erp/events")
    bridge = service(module, sessions, lambda request: httpx.Response(200, json={"enqueued": True, "event_id": event_id}))
    with pytest.raises(module.ConnectorUnavailable):
        await bridge.deliver_outcome(tenant_id="t1", env="prod", application_id="shop-a", decision_id="d1",
            idempotency_key="decision.settled:d1:primary", payload={"tenant_id": "t1", "env": "prod",
                "decision_id": "d1", "window": "primary"})


def bridge_module():
    assert importlib.util.find_spec("thor.connectors"), (
        "registered HTTP connector package is missing")
    return importlib.import_module("thor.connectors.bridge")


def event(event_id="e1", kind="order.cancelled", *, scope=None,
          age=60, published_age=30, payload=None):
    scope = scope or {"tenant_id": "t1", "env": "prod", "application_id": "shop-a"}
    return {"schema_version": 1, **scope, "id": event_id,
            "event_type": kind, "payload": payload or {"order_id": "o1"},
            "occurred_at": (NOW - timedelta(seconds=age)).isoformat(),
            "published_at": (NOW - timedelta(seconds=published_age)).isoformat()}


def page(request, events=(), *, has_more=False):
    body = json.loads(request.content)
    return {"schema_version": 1,
            **{k: body[k] for k in ("tenant_id", "env", "application_id", "source_id")},
            "events": list(events), "has_more": has_more,
            "next_published_at": events[-1]["published_at"] if events else body["after_published_at"],
            "next_id": events[-1]["id"] if events else body["after_id"],
            "observed_at": NOW.isoformat()}


async def seed(factory, *, app="shop-a", tenant="t1", env="prod",
               endpoint="https://erp.owner.test/internal/erp/events", operation=OP):
    from thor.domain.agent_control_models import (
        AccessPolicy, AgentBinding, Application, Capability, Connector, DataSource)
    suffix = f"{tenant}-{env}-{app}-{operation}"
    scope = {"tenant_id": tenant, "env": env}
    async with factory() as db:
        if await db.scalar(select(Application).where(
                Application.application_id == app, Application.tenant_id == tenant,
                Application.env == env)) is None:
            db.add(Application(application_id=app, name=app, version="1.0.0",
                contract_version="1.0.0", **scope))
            await db.flush()
        connector = Connector(connector_id=f"connector-{suffix}", version="1.0.0",
            protocol="http_api", endpoint=endpoint,
            secret_ref="env://THOR_SIGNAL_TEST_TOKEN", **scope)
        db.add(connector)
        await db.flush()
        source = DataSource(source_id=f"source-{suffix}", version="1.0.0",
            connector_id=connector.connector_id, protocol="http_api", endpoint=endpoint,
            schema_allowlist=["signals.v1" if operation == OP else "outcomes.v1"],
            data_classification="internal", access_mode="read_only" if operation == OP else "read_write",
            **scope)
        cap = Capability(application_id=app, name=operation, version="1.0.0",
            access="read" if operation == OP else "write", risk_level="low",
            idempotency_key="decision_id" if operation == DELIVER else "",
            operation_scope=[operation], **scope)
        policy = AccessPolicy(policy_id=f"policy-{suffix}", application_id=app,
            version="1.0.0", effect="allow", operation_scope=[operation],
            resource_scope=[f"connector_id:{connector.connector_id}", f"data_source_id:{source.source_id}",
                            f"endpoint:{endpoint}", f"operation:{operation}"], **scope)
        db.add_all([source, cap, policy])
        await db.flush()
        db.add(AgentBinding(binding_id=f"binding-{suffix}", version="1.0.0",
            application_id=app, capability_name=operation, capability_version="1.0.0",
            data_source_id=source.source_id, policy_id=policy.policy_id,
            operation_scope=[operation], expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc), **scope))
        await db.commit()
    return suffix


@pytest.fixture
async def runtime(tmp_path, monkeypatch):
    module = bridge_module()
    models = importlib.import_module("thor.domain.connector_models")
    from thor.domain.agent_control_models import (
        Application, Capability, Connector, DataSource, AccessPolicy, AgentBinding)
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'thor-signals.sqlite'}")
    async with engine.begin() as db:
        for model in (Application, Capability, Connector, DataSource, AccessPolicy, AgentBinding,
                      models.ConnectorCheckpoint, models.SignalObservation):
            await db.run_sync(model.__table__.create)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    await seed(sessions)
    monkeypatch.setenv("THOR_SIGNAL_TEST_TOKEN", TOKEN)
    yield module, models, engine, sessions
    await engine.dispose()


def service(module, sessions, handler, **kwargs):
    return module.RegisteredSignalBridge(registry_sessions=sessions,
        state_sessions=sessions, http_transport=httpx.MockTransport(handler), **kwargs)


@pytest.mark.asyncio
async def test_connector_checkpoint_and_rolling_values_survive_restart_and_replay(runtime):
    module, models, engine, sessions = runtime
    events = [event("e1", "order.refunded", age=200, published_age=190,
                    payload={"order_id": "o1", "refunded_cents": 100}),
              event("e2", "order.refunded", age=120, published_age=100,
                    payload={"order_id": "o1", "refunded_cents": 180}),
              event("e3", age=60, published_age=30)]
    requests = []

    def owner(request):
        requests.append(json.loads(request.content))
        assert request.headers["x-connector-token"] == TOKEN
        assert "authorization" not in request.headers
        assert "x-internal-token" not in request.headers
        assert request.url.path == "/internal/erp/events/signals/observations/v1"
        body = requests[-1]
        remaining = [e for e in events if (e["published_at"], e["id"]) >
                     (body["after_published_at"] or "", body["after_id"])]
        return httpx.Response(200, json=page(request, remaining[:2], has_more=len(remaining) > 2))

    scope = {"tenant_id": "t1", "env": "prod", "application_id": "shop-a"}
    first = service(module, sessions, owner, page_size=2)
    assert await first.poll(**scope) == 3
    await engine.dispose()  # Real file-backed restart, not a new Python cache.
    restarted = service(module, sessions, owner, page_size=2)
    values = await restarted.signals(**scope, now=NOW)
    assert values["commerce.order.refunded_cents"] == 180
    assert values["commerce.order.cancel_count"] == 1
    assert requests[-1]["after_id"] == "e3"
    async with sessions() as db:
        checkpoint = await db.scalar(select(models.ConnectorCheckpoint))
        checkpoint.published_at = None
        checkpoint.event_id = ""
        checkpoint.caught_up_at = None
        await db.commit()
    assert await restarted.poll(**scope) == 0
    async with sessions() as db:
        assert await db.scalar(select(func.count()).select_from(models.SignalObservation)) == 3
        assert (await db.scalar(select(models.ConnectorCheckpoint))).event_id == "e3"


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [("tenant_id", "other"), ("env", "sim"),
    ("application_id", "shop-b"), ("schema_version", 2), ("source_id", "other")])
async def test_connector_rejects_scope_or_schema_response_without_checkpoint(runtime, field, value):
    module, models, _, sessions = runtime
    def owner(request):
        body = page(request, [event()])
        body[field] = value
        return httpx.Response(200, json=body)
    bridge = service(module, sessions, owner)
    with pytest.raises(module.ConnectorUnavailable):
        await bridge.poll(tenant_id="t1", env="prod", application_id="shop-a")
    async with sessions() as db:
        assert await db.scalar(select(func.count()).select_from(models.SignalObservation)) == 0
        assert await db.scalar(select(func.count()).select_from(models.ConnectorCheckpoint)) == 0


@pytest.mark.asyncio
async def test_connector_observations_and_cursor_rollback_together(runtime):
    module, models, _, sessions = runtime
    from sqlalchemy import event as sql_event
    def reject_checkpoint(mapper, connection, target):
        raise RuntimeError("checkpoint disk write failed")
    sql_event.listen(models.ConnectorCheckpoint, "before_insert", reject_checkpoint)
    bridge = service(module, sessions, lambda r: httpx.Response(200, json=page(r, [event()])))
    try:
        with pytest.raises(module.ConnectorUnavailable):
            await bridge.poll(tenant_id="t1", env="prod", application_id="shop-a")
    finally:
        sql_event.remove(models.ConnectorCheckpoint, "before_insert", reject_checkpoint)
    async with sessions() as db:
        assert await db.scalar(select(func.count()).select_from(models.SignalObservation)) == 0
    assert await bridge.poll(tenant_id="t1", env="prod", application_id="shop-a") == 1


@pytest.mark.asyncio
async def test_connector_reauthorizes_every_read_and_never_uses_stale_values(runtime):
    module, _, _, sessions = runtime
    from thor.domain.agent_control_models import AccessPolicy
    calls = []
    bridge = service(module, sessions, lambda r: (calls.append(r) or
        httpx.Response(200, json=page(r, [event()] if len(calls) == 1 else []))))
    scope = {"tenant_id": "t1", "env": "prod", "application_id": "shop-a"}
    assert (await bridge.signals(**scope, now=NOW))["commerce.order.cancel_count"] == 1
    async with sessions() as db:
        await db.execute(update(AccessPolicy).values(effect="deny"))
        await db.commit()
    with pytest.raises(module.ConnectorUnavailable):
        await bridge.signals(**scope, now=NOW)
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_connector_registered_apps_and_envs_are_isolated(runtime):
    module, _, _, sessions = runtime
    await seed(sessions, app="shop-b")
    await seed(sessions, env="sim")
    calls = []
    def owner(request):
        body = json.loads(request.content)
        calls.append(body)
        scope = {k: body[k] for k in ("tenant_id", "env", "application_id")}
        rows = [event(scope=scope)] if body["env"] == "prod" and body["application_id"] == "shop-a" and not body["after_id"] else []
        return httpx.Response(200, json=page(request, rows))
    bridge = service(module, sessions, owner)
    assert (await bridge.signals(tenant_id="t1", env="prod", application_id="shop-a", now=NOW))["commerce.order.cancel_count"] == 1
    assert (await bridge.signals(tenant_id="t1", env="prod", application_id="shop-b", now=NOW))["commerce.order.cancel_count"] == 0
    assert (await bridge.signals(tenant_id="t1", env="sim", application_id="shop-a", now=NOW))["commerce.order.cancel_count"] == 0
    with pytest.raises(module.ConnectorUnavailable):
        await bridge.signals(tenant_id="foreign", env="prod", application_id="shop-a", now=NOW)
    assert len(calls) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["file:///etc/passwd", "https://user:password@owner.test",
    "https://owner.test?token=secret", "https://owner.test/#fragment", "http://owner.test"])
async def test_connector_rejects_unsafe_base_urls_before_network(runtime, endpoint):
    module, _, _, sessions = runtime
    from thor.domain.agent_control_models import Connector, DataSource
    async with sessions() as db:
        await db.execute(update(Connector).values(endpoint=endpoint))
        await db.execute(update(DataSource).values(endpoint=endpoint))
        await db.commit()
    def no_network(request):
        pytest.fail("unsafe connector made a network request")
    with pytest.raises(module.ConnectorUnavailable):
        await service(module, sessions, no_network).poll(tenant_id="t1", env="prod", application_id="shop-a")


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["offline", "oversized", "redirect", "bad_cursor", "bad_event", "nan"])
async def test_connector_invalid_or_unavailable_owner_is_pending(runtime, failure):
    module, models, _, sessions = runtime
    def owner(request):
        if failure == "offline":
            raise httpx.ConnectError("owner offline", request=request)
        if failure == "oversized":
            return httpx.Response(200, content=b" " * (1024 * 1024 + 1))
        if failure == "redirect":
            return httpx.Response(307, headers={"location": "https://other.test"})
        body = page(request, [event()])
        if failure == "bad_cursor":
            body["next_id"] = "not-last-event"
        if failure == "bad_event":
            body["events"][0]["env"] = "sim"
        if failure == "nan":
            body["events"][0].update(event_type="order.refunded", payload={"order_id": "o1", "refunded_cents": float("nan")})
            return httpx.Response(200, content=json.dumps(body))
        return httpx.Response(200, json=body)
    with pytest.raises(module.ConnectorUnavailable):
        await service(module, sessions, owner).signals(tenant_id="t1", env="prod", application_id="shop-a", now=NOW)
    async with sessions() as db:
        assert await db.scalar(select(func.count()).select_from(models.SignalObservation)) == 0


@pytest.mark.asyncio
async def test_signal_connector_does_not_settle_after_repeated_unavailability(monkeypatch):
    from thor.intelligence.outcome import resolvers, settler
    assert "*" in resolvers.default_resolvers(), "registered application resolver is not loaded"
    async def offline(*args, **kwargs):
        raise resolvers.ResolverPendingError("registered source unavailable")
    resolver = resolvers.default_resolvers()["*"]
    monkeypatch.setattr(resolver, "observe", offline)
    service = settler.OutcomeSettler(resolvers={"*": resolver}, max_resolve_attempts=1)
    decision = SimpleNamespace(id="d1", tenant_id="t1", env="prod", application_id="shop-a",
        domain="commerce", snapshot_json={"signals": {}}, expected_signal="commerce.order.cancel_count",
        acted_at=NOW.replace(tzinfo=None), activation_lag_sec=0, observation_window_sec=0)
    class NoWrites:
        def add(self, row):
            pytest.fail("unavailable source became a terminal outcome")
    for _ in range(4):
        assert await service._settle_one(NoWrites(), decision, now=NOW.replace(tzinfo=None)) is None
    assert service._fail_counts == {}


@pytest.mark.asyncio
async def test_connector_outcome_delivery_uses_application_binding_and_idempotency(runtime):
    module, _, _, sessions = runtime
    await seed(sessions, operation=DELIVER, endpoint="https://erp-a.owner.test/internal/erp/events")
    await seed(sessions, app="shop-b", operation=DELIVER, endpoint="https://erp-b.owner.test/internal/erp/events")
    requests = []
    def owner(request):
        requests.append(request)
        return httpx.Response(200, json={"enqueued": True, "event_id": "erp-e1"})
    bridge = service(module, sessions, owner)
    payload = {"tenant_id": "t1", "env": "prod", "decision_id": "d1", "window": "primary"}
    for app in ("shop-a", "shop-a", "shop-b"):
        assert await bridge.deliver_outcome(tenant_id="t1", env="prod", application_id=app,
            decision_id="d1", idempotency_key="decision.settled:d1:primary", payload=payload)
    assert [r.url.host for r in requests] == ["erp-a.owner.test", "erp-a.owner.test", "erp-b.owner.test"]
    assert {r.headers["idempotency-key"] for r in requests} == {"decision.settled:d1:primary"}
    assert all(r.headers["x-connector-token"] == TOKEN for r in requests)
    with pytest.raises(module.ConnectorUnavailable):
        await bridge.deliver_outcome(tenant_id="t1", env="sim", application_id="shop-a",
            decision_id="d1", idempotency_key="decision.settled:d1:primary", payload=payload)


@pytest.mark.asyncio
async def test_signal_connector_lifecycle_starts_and_cancels_worker(monkeypatch):
    bridge_module()
    from thor import main
    lifecycle = importlib.import_module("thor.connectors.lifecycle")
    import asyncio
    started = asyncio.Event()
    stopped = asyncio.Event()
    async def worker():
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()
    monkeypatch.setattr(lifecycle, "registered_signal_loop", worker)
    monkeypatch.setattr(lifecycle.settings, "OUTCOME_SETTLER_ENABLED", False)
    monkeypatch.setenv("THOR_SIGNAL_CONNECTORS_ENABLED", "true")
    monkeypatch.setattr(main, "validate_agent_environment", lambda *args: None)
    monkeypatch.setattr(main, "setup_tracing", lambda *args: None)
    from thor.core import nacos_registry
    monkeypatch.setattr(nacos_registry, "register_app", lambda *args, **kwargs: None)
    monkeypatch.setattr(nacos_registry, "deregister_app", lambda *args: None)
    import thor.intelligence.trajectory_archive as archive
    monkeypatch.setattr(archive, "trajectory_archive_loop", lambda: asyncio.Event().wait())
    async with main.lifespan(main.app):
        await asyncio.wait_for(started.wait(), timeout=1)
    assert stopped.is_set()


@pytest.mark.asyncio
async def test_connector_checkpoint_supports_owner_context_already_opened_transaction(runtime):
    module, models, _, sessions = runtime
    @asynccontextmanager
    async def owner_context():
        async with sessions() as db:
            # PostgreSQL service/tenant context SQL starts the session transaction.
            await db.execute(select(1))
            yield db
    bridge = module.RegisteredSignalBridge(registry_sessions=sessions, state_sessions=owner_context,
        http_transport=httpx.MockTransport(lambda r: httpx.Response(200, json=page(r, [event()]))))
    assert await bridge.poll(tenant_id="t1", env="prod", application_id="shop-a") == 1
    async with sessions() as db:
        assert (await db.scalar(select(models.ConnectorCheckpoint))).event_id == "e1"
        assert await db.scalar(select(func.count()).select_from(models.SignalObservation)) == 1


@pytest.mark.asyncio
async def test_connector_concurrent_consumers_preserve_atomic_cursor_and_source_identity(runtime):
    module, models, _, sessions = runtime
    import asyncio
    arrived = 0
    ready = asyncio.Event()
    async def owner(request):
        nonlocal arrived
        body = json.loads(request.content)
        if not body["after_id"]:
            arrived += 1
            if arrived == 2:
                ready.set()
            await asyncio.wait_for(ready.wait(), timeout=2)
        return httpx.Response(200, json=page(request, [event()] if not body["after_id"] else []))
    scope = {"tenant_id": "t1", "env": "prod", "application_id": "shop-a"}
    results = await asyncio.gather(*(service(module, sessions, owner).poll(**scope) for _ in range(2)),
                                   return_exceptions=True)
    assert sum(v for v in results if isinstance(v, int)) == 1
    assert all(isinstance(v, (int, module.ConnectorUnavailable)) for v in results)
    async with sessions() as db:
        assert await db.scalar(select(func.count()).select_from(models.SignalObservation)) == 1
        assert (await db.scalar(select(models.ConnectorCheckpoint))).event_id == "e1"


@pytest.mark.asyncio
async def test_connector_source_id_collision_rolls_back_without_advancing_cursor(runtime):
    module, models, _, sessions = runtime
    responses = 0
    def owner(request):
        nonlocal responses
        responses += 1
        item = event() if responses == 1 else event(published_age=10, payload={"order_id": "forged-order"})
        return httpx.Response(200, json=page(request, [item]))
    bridge = service(module, sessions, owner)
    scope = {"tenant_id": "t1", "env": "prod", "application_id": "shop-a"}
    assert await bridge.poll(**scope) == 1
    with pytest.raises(module.ConnectorUnavailable):
        await bridge.poll(**scope)
    async with sessions() as db:
        assert (await db.scalar(select(models.ConnectorCheckpoint))).published_at == (NOW - timedelta(seconds=30)).replace(tzinfo=None)
        assert (await db.scalar(select(models.SignalObservation))).payload == {"order_id": "o1"}


@pytest.mark.asyncio
async def test_connector_replay_budget_stays_pending_until_authoritative_empty_page(runtime):
    module, _, _, sessions = runtime
    def owner(request):
        body = json.loads(request.content)
        item = event("e1", published_age=30) if not body["after_id"] else event("e2", published_age=10)
        return httpx.Response(200, json=page(request, [item] if body["after_id"] != "e2" else [],
                                           has_more=body["after_id"] != "e2"))
    bridge = service(module, sessions, owner, page_size=1, max_pages=1)
    scope = {"tenant_id": "t1", "env": "prod", "application_id": "shop-a"}
    for _ in range(2):
        with pytest.raises(module.ConnectorUnavailable):
            await bridge.signals(**scope, now=NOW)
    restarted = service(module, sessions, owner, page_size=1, max_pages=1)
    assert (await restarted.signals(**scope, now=NOW))["commerce.order.cancel_count"] == 2


@pytest.mark.asyncio
async def test_connector_settlement_and_durable_outcome_relay_recover_after_restart(runtime, monkeypatch):
    module, _, engine, sessions = runtime
    from thor.domain.models import AgentDecision, DecisionOutcome, DecisionOutcomeEventOutbox
    from thor.domain.metric_models import MetricSpec
    from thor.domain.guard_models import ExogenousShockRecord
    from thor.intelligence.outcome import settler
    async with engine.begin() as db:
        for model in (AgentDecision, DecisionOutcome, DecisionOutcomeEventOutbox, MetricSpec, ExogenousShockRecord):
            await db.run_sync(model.__table__.create)
    await seed(sessions, operation=DELIVER, endpoint="https://erp-a.owner.test/internal/erp/events")
    async with sessions() as db:
        db.add_all([AgentDecision(id="d1", tenant_id="t1", env="prod", application_id="shop-a",
            domain="commerce", status="executed", expected_signal="commerce.order.cancel_count",
            expected_direction="up", expected_min_delta=1, snapshot_json={"signals": {"commerce.order.cancel_count": 0}},
            acted_at=(NOW - timedelta(minutes=5)).replace(tzinfo=None)),
            AgentDecision(id="unregistered", tenant_id="t1", env="prod", application_id="absent",
                domain="commerce", status="executed", expected_signal="commerce.order.cancel_count",
                snapshot_json={"signals": {}}, acted_at=(NOW - timedelta(days=5)).replace(tzinfo=None))])
        await db.commit()
    accepted = {}
    attempts = []
    def owner(request):
        body = json.loads(request.content)
        if request.url.path.endswith("observations/v1"):
            return httpx.Response(200, json=page(request, [event()] if not body["after_id"] else []))
        assert request.url.host == "erp-a.owner.test"
        assert request.headers["x-application-id"] == "shop-a"
        assert request.headers["x-environment"] == "prod"
        key = request.headers["idempotency-key"]
        accepted.setdefault(key, body)
        attempts.append(key)
        if len(attempts) == 1:
            raise httpx.ConnectError("connection lost after owner commit", request=request)
        return httpx.Response(200, json={"enqueued": True, "event_id": "erp-e1"})
    monkeypatch.setattr(module, "_bridge", service(module, sessions, owner))
    monkeypatch.setattr(settler.db_mod, "session_for", lambda name: sessions())
    async def backfill(*args, **kwargs):
        return None
    monkeypatch.setattr(settler, "_backfill_trajectory", backfill)
    clock = NOW.replace(tzinfo=None)
    first = settler.OutcomeSettler()
    result = await first.run_once(now=clock)
    assert [(r.decision_id, r.verdict) for r in result.settled] == [("d1", "hit")]
    async with sessions() as db:
        row = await db.scalar(select(DecisionOutcomeEventOutbox))
        assert row.available_at == clock
    assert await first.deliver_pending_events(now=clock) == 0
    assert attempts == ["decision.settled:d1:primary"]
    assert await first.deliver_pending_events(now=clock) == 0
    assert len(attempts) == 1
    await engine.dispose()
    restarted = settler.OutcomeSettler()
    assert (await restarted.run_once(now=clock + timedelta(seconds=5))).candidates == 0
    assert await restarted.deliver_pending_events(now=clock + timedelta(seconds=5)) == 1
    assert len(accepted) == 1
    assert attempts == ["decision.settled:d1:primary"] * 2
    async with sessions() as db:
        outcome = await db.scalar(select(DecisionOutcome))
        assert outcome.application_id == "shop-a"
        assert await db.scalar(select(func.count()).select_from(DecisionOutcome)) == 1
        row = await db.scalar(select(DecisionOutcomeEventOutbox))
        assert row.status == "sent"
        assert row.attempts == 2


@pytest.mark.asyncio
async def test_signal_connector_scheduled_consumption_discovers_only_runtime_environment(runtime, monkeypatch):
    module, models, _, sessions = runtime
    from thor.connectors.lifecycle import consume_registered_signals_once, settings
    monkeypatch.setattr(settings, "THOR_AGENT_ENV", "prod")
    await seed(sessions, env="sim")
    calls = []
    def owner(request):
        calls.append(json.loads(request.content))
        return httpx.Response(200, json=page(request, [event()] if not calls[-1]["after_id"] else []))
    bridge = service(module, sessions, owner)
    assert await consume_registered_signals_once(bridge) == 1
    assert [c["env"] for c in calls] == ["prod"]
    async with sessions() as db:
        assert await db.scalar(select(func.count()).select_from(models.SignalObservation)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("authority", ["Application", "Capability", "DataSource", "Connector", "AgentBinding", "AccessPolicy"])
async def test_connector_disabled_registry_authority_never_reaches_owner(runtime, authority):
    module, _, _, sessions = runtime
    from thor.domain import agent_control_models
    model = getattr(agent_control_models, authority)
    status = "revoked" if authority == "AgentBinding" else "inactive"
    async with sessions() as db:
        await db.execute(update(model).values(status=status))
        await db.commit()
    def no_owner(request):
        pytest.fail("disabled registry authority reached owner")
    with pytest.raises(module.ConnectorUnavailable):
        await service(module, sessions, no_owner).signals(tenant_id="t1", env="prod", application_id="shop-a", now=NOW)


@pytest.mark.asyncio
@pytest.mark.parametrize("reference", ["env://INTERNAL_TOKEN", "env://COMMERCE_INTERNAL_TOKEN",
    "env://USER_JWT", "file://../USER_TOKEN"])
async def test_connector_rejects_global_or_user_secret_references(runtime, reference):
    module, _, _, sessions = runtime
    from thor.domain.agent_control_models import Connector
    async with sessions() as db:
        await db.execute(update(Connector).values(secret_ref=reference))
        await db.commit()
    with pytest.raises(module.ConnectorUnavailable):
        await service(module, sessions, lambda r: pytest.fail("forbidden credential reached owner")).poll(
            tenant_id="t1", env="prod", application_id="shop-a")


@pytest.mark.asyncio
async def test_connector_bounds_streamed_owner_body_without_content_length(runtime):
    module, models, _, sessions = runtime
    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            for _ in range(1025):
                yield b" " * 1024
    bridge = service(module, sessions, lambda r: httpx.Response(200, stream=Body()))
    with pytest.raises(module.ConnectorUnavailable, match="exceeds limit"):
        await bridge.poll(tenant_id="t1", env="prod", application_id="shop-a")
    async with sessions() as db:
        assert await db.scalar(select(func.count()).select_from(models.ConnectorCheckpoint)) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("model_name", ["ConnectorCheckpoint", "SignalObservation"])
async def test_connector_storage_rejects_empty_application_scope(runtime, model_name):
    _, models, _, sessions = runtime
    from sqlalchemy.exc import IntegrityError
    common = dict(tenant_id="t1", env="prod", application_id="", source_id="source-a")
    if model_name == "ConnectorCheckpoint":
        row = models.ConnectorCheckpoint(**common, connector_id="c1", owner_fingerprint="x" * 64)
    else:
        row = models.SignalObservation(**common, source_event_id="e1", event_type="order.cancelled",
            payload={"order_id": "o1"}, content_hash="x" * 64, occurred_at=NOW.replace(tzinfo=None),
            published_at=NOW.replace(tzinfo=None))
    async with sessions() as db:
        db.add(row)
        with pytest.raises(IntegrityError):
            await db.commit()


@pytest.mark.asyncio
async def test_connector_checkpoint_schema_constraint_fails_closed(runtime):
    _, models, _, sessions = runtime
    from sqlalchemy.exc import IntegrityError
    async with sessions() as db:
        db.add(models.ConnectorCheckpoint(tenant_id="t1", env="prod", application_id="shop-a",
            source_id="source-a", connector_id="c1", owner_fingerprint="x" * 64, schema_version=2))
        with pytest.raises(IntegrityError):
            await db.commit()
