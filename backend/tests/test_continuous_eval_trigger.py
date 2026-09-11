"""3G0 trigger-envelope boundary for continuous evaluation.

This is deliberately a seam test: it does not start Kafka or a scheduler.
"""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from thor.intelligence.continuous.eval import (
    BaselineDecision,
    ContinuousEvalReport,
    ContinuousEvalService,
    EvalResult,
    EvalRun,
)
from thor.intelligence.continuous.eval_trigger import (
    ContinuousEvalTriggerConsumer,
    EvalTriggerError,
)
from thor.intelligence.continuous.eval_registry import ContinuousEvalRegistryAdapter
from thor.domain.eval_models import EvalRegistryCase, EvalRegistryResult, EvalRegistryRun
from thor.governance import eval_registry_repo as registry_repo
from thor_platform.db_bindings import PLATFORM


BASE = "2026-08-24T12:00:00+00:00"


def _envelope(**overrides):
    value = {
        "event_id": "eval-event-1",
        "schema_version": 1,
        "trace_id": "trace-1",
        "aggregate_type": "eval_suite",
        "aggregate_id": "suite-row-1",
        "tenant_id": "tenant-a",
        "event_type": "scheduled_eval",
        "occurred_at": BASE,
        "env": "sim",
        "payload": {
            "suite_id": "suite-row-1",
            "suite_key": "routing",
            "suite_version": 2,
            "trigger_source": "cron:nightly",
            "trigger_version": "v1",
        },
    }
    value.update(overrides)
    return value


class _ScopeAuthority:
    def __init__(self):
        self.calls = []
        self.receipts = {}

    async def validate_trigger_scope(self, *, event, suite_id):
        self.calls.append((event, suite_id))
        if suite_id != "suite-row-1":
            raise ValueError("suite_id_scope_conflict")
        return self.receipts.get(event.event_id)

    def persist(self, *, event, suite_id, status, run_id):
        self.receipts[event.event_id] = {
            "event_id": event.event_id,
            "fingerprint": event.metadata["trigger_envelope_fingerprint"],
            "scope": (event.tenant_id, event.env, suite_id,
                      event.suite_key, event.suite_version),
            "status": status,
            "run_id": run_id,
            "lineage": event.as_lineage(),
        }


class _Authority:
    def __init__(self):
        self.calls = []
        self.scope = None

    async def handle(self, event):
        self.calls.append(event)
        run = EvalRun(
            run_id="run-1", run_key="continuous-eval:run-1",
            tenant_id=event.tenant_id, env=event.env,
            suite_key=event.suite_key, suite_version=event.suite_version,
            trigger=event.trigger, trigger_event_id=event.event_id,
            started_at=datetime(2026, 8, 24, 12, tzinfo=timezone.utc),
            lineage=event.as_lineage())
        result = EvalResult(
            run_id=run.run_id, tenant_id=event.tenant_id, env=event.env,
            suite_key=event.suite_key, suite_version=event.suite_version,
            score=.9, passed=True, sample_count=1, status="completed",
            metrics={}, evidence={},
            lineage={**event.as_lineage(), "run_id": run.run_id})
        report = ContinuousEvalReport(
            run=run, result=result,
            baseline=BaselineDecision(status="no_regression", baseline_count=2),
            alert=None, status="no_regression")
        if self.scope is not None:
            self.scope.persist(event=event,
                               suite_id=event.metadata["trigger_aggregate_id"],
                               status=report.status, run_id=run.run_id)
        return report


def _consumer(authority=None, scope=None):
    authority = authority or _Authority()
    scope = scope or _ScopeAuthority()
    if isinstance(authority, _Authority) and isinstance(scope, _ScopeAuthority):
        authority.scope = scope
    return ContinuousEvalTriggerConsumer(continuous_eval=authority, registry_scope=scope)


@pytest.mark.asyncio
async def test_accepted_envelope_is_scoped_persisted_and_acked_with_secret_free_lineage():
    authority, scope = _Authority(), _ScopeAuthority()
    consumer = _consumer(authority, scope)
    acked, nacked = [], []

    receipt = await consumer.consume(
        _envelope(), ack=lambda value: acked.append(value),
        nack=lambda value: nacked.append(value))

    assert receipt.status == "no_regression"
    assert receipt.scope == ("tenant-a", "sim", "suite-row-1", "routing", 2)
    assert receipt.lineage == {
        "trigger_event_id": "eval-event-1", "event_type": "scheduled_eval",
        "trigger": "scheduled", "trigger_source": "cron:nightly",
        "trigger_version": "v1", "occurred_at": BASE,
    }
    assert acked == [receipt]
    assert nacked == []
    assert len(authority.calls) == 1
    # One pre-run scope read plus one post-write durable Registry readback.
    assert len(scope.calls) == 2
    assert authority.calls[0].metadata["trigger_source"] == "cron:nightly"
    assert authority.calls[0].metadata["trigger_version"] == "v1"
    assert authority.calls[0].metadata["trigger_trace_id"] == "trace-1"
    assert authority.calls[0].metadata["trigger_schema_version"] == "1"


@pytest.mark.asyncio
async def test_exact_replay_returns_the_same_receipt_without_second_authority_mutation():
    authority = _Authority()
    consumer = _consumer(authority)
    first_acks, replay_acks = [], []
    first = await consumer.consume(_envelope(), ack=first_acks.append, nack=lambda _v: None)
    replay = await consumer.consume(_envelope(), ack=replay_acks.append, nack=lambda _v: None)

    assert replay is first
    assert first_acks == [first]
    assert replay_acks == [first]
    assert len(authority.calls) == 1


@pytest.mark.asyncio
async def test_same_event_id_with_mutated_payload_is_rejected_before_scope_or_authority_call():
    authority, scope = _Authority(), _ScopeAuthority()
    consumer = _consumer(authority, scope)
    await consumer.consume(_envelope(), ack=lambda _v: None, nack=lambda _v: None)
    nacks = []

    with pytest.raises(EvalTriggerError, match="event_id_payload_conflict"):
        await consumer.consume(
            _envelope(payload={**_envelope()["payload"], "trigger_version": "v2"}),
            ack=lambda _v: None, nack=nacks.append)

    assert len(authority.calls) == 1
    assert len(scope.calls) == 2
    assert nacks[0].retryable is False
    assert nacks[0].code == "event_id_payload_conflict"


@pytest.mark.asyncio
@pytest.mark.parametrize("schema_version", [True, 2, 1.0, "1"])
async def test_only_domain_event_schema_v1_is_accepted(schema_version):
    authority = _Authority()
    consumer = _consumer(authority)
    nacks = []

    with pytest.raises(EvalTriggerError, match="schema_version_invalid"):
        await consumer.consume(
            _envelope(schema_version=schema_version), ack=lambda _v: None,
            nack=nacks.append)

    assert authority.calls == []
    assert nacks[0].retryable is False


@pytest.mark.asyncio
async def test_same_event_id_with_changed_trace_id_conflicts_before_scope_or_authority():
    authority, scope = _Authority(), _ScopeAuthority()
    consumer = _consumer(authority, scope)
    await consumer.consume(_envelope(), ack=lambda _v: None, nack=lambda _v: None)
    nacks = []

    with pytest.raises(EvalTriggerError, match="event_id_payload_conflict"):
        await consumer.consume(_envelope(trace_id="trace-2"), ack=lambda _v: None,
                               nack=nacks.append)

    assert len(authority.calls) == 1
    assert len(scope.calls) == 2
    assert nacks[0].retryable is False


@pytest.mark.asyncio
async def test_replay_scope_must_return_an_exact_bound_registry_receipt():
    class _ForgedReplayScope:
        async def validate_trigger_scope(self, *, event, suite_id):
            del event, suite_id
            return {"status": "no_regression", "run_id": "run-1", "extra": "ignored"}

    authority = _Authority()
    consumer = _consumer(authority, _ForgedReplayScope())
    nacks = []
    with pytest.raises(EvalTriggerError, match="^registry_replay_receipt_invalid$"):
        await consumer.consume(_envelope(), ack=lambda _v: pytest.fail("must not ack"),
                               nack=nacks.append)
    assert authority.calls == []
    assert len(nacks) == 1
    assert nacks[0].code == "registry_replay_receipt_invalid"
    assert nacks[0].retryable is False


@pytest.mark.asyncio
async def test_unsafe_forged_replay_run_id_is_normalized_and_non_retryable():
    class _UnsafeReplayScope:
        async def validate_trigger_scope(self, *, event, suite_id):
            return {
                "event_id": event.event_id,
                "fingerprint": event.metadata["trigger_envelope_fingerprint"],
                "scope": (event.tenant_id, event.env, suite_id,
                          event.suite_key, event.suite_version),
                "status": "no_regression",
                "run_id": "token=do-not-leak",
                "lineage": event.as_lineage(),
            }

    authority = _Authority()
    consumer = _consumer(authority, _UnsafeReplayScope())
    nacks = []
    with pytest.raises(EvalTriggerError, match="^registry_replay_receipt_invalid$") as exc_info:
        await consumer.consume(_envelope(), ack=lambda _v: pytest.fail("must not ack"),
                               nack=nacks.append)
    assert "do-not-leak" not in str(exc_info.value)
    assert authority.calls == []
    assert nacks[0].code == "registry_replay_receipt_invalid"
    assert nacks[0].retryable is False


@pytest.mark.asyncio
@pytest.mark.parametrize("field, value", [
    ("event_type", "unknown_eval"), ("env", "staging"),
    ("extra", "not-allowed"),
])
async def test_unknown_envelope_values_fail_loud_and_never_ack(field, value):
    consumer = _consumer()
    envelope = _envelope()
    envelope[field] = value
    nacks = []

    with pytest.raises(EvalTriggerError):
        await consumer.consume(envelope, ack=lambda _v: pytest.fail("must not ack"),
                               nack=nacks.append)

    assert nacks and nacks[0].retryable is False


@pytest.mark.asyncio
async def test_drift_requires_a_non_secret_reason_and_maps_to_existing_drift_trigger():
    authority = _Authority()
    consumer = _consumer(authority)
    payload = {**_envelope()["payload"], "trigger_source": "drift-detector",
               "trigger_version": "3", "drift_kind": "quality"}
    receipt = await consumer.consume(
        _envelope(event_id="drift-1", event_type="drift_eval", payload=payload),
        ack=lambda _v: None, nack=lambda _v: None)

    assert receipt.lineage["trigger"] == "drift"
    assert receipt.lineage["drift_kind"] == "quality"
    assert authority.calls[0].trigger == "drift"


@pytest.mark.asyncio
async def test_bare_credential_like_trigger_lineage_is_rejected_before_authority():
    authority = _Authority()
    consumer = _consumer(authority)
    payload = {**_envelope()["payload"],
               "trigger_source": "https://operator:password@example.invalid"}
    nacks = []

    with pytest.raises(EvalTriggerError, match="trigger_source_unsafe"):
        await consumer.consume(_envelope(payload=payload), ack=lambda _v: None,
                               nack=nacks.append)

    assert authority.calls == []
    assert nacks[0].retryable is False


@pytest.mark.asyncio
async def test_credential_shaped_event_identity_is_secret_free_and_non_retryable():
    authority = _Authority()
    consumer = _consumer(authority)
    nacks = []

    with pytest.raises(EvalTriggerError, match="^event_id_unsafe$") as exc_info:
        await consumer.consume(
            _envelope(event_id="token=do-not-leak"),
            ack=lambda _v: pytest.fail("must not ack"), nack=nacks.append)

    assert str(exc_info.value) == "event_id_unsafe"
    assert "do-not-leak" not in str(exc_info.value)
    assert authority.calls == []
    assert nacks[0].code == "event_id_unsafe"
    assert nacks[0].retryable is False


@pytest.mark.asyncio
@pytest.mark.parametrize("drift_kind", [
    "https://a:password@host", "x" * 129,
])
async def test_unsafe_or_overlong_drift_kind_is_rejected_before_authority(drift_kind):
    authority = _Authority()
    consumer = _consumer(authority)
    payload = {**_envelope()["payload"], "trigger_source": "drift-detector",
               "trigger_version": "3", "drift_kind": drift_kind}
    nacks = []

    with pytest.raises(EvalTriggerError, match="drift_kind_unsafe"):
        await consumer.consume(
            _envelope(event_type="drift_eval", payload=payload), ack=lambda _v: None,
            nack=nacks.append)

    assert authority.calls == []
    assert nacks[0].retryable is False


@pytest.mark.asyncio
async def test_authority_failure_nacks_retry_and_does_not_create_a_receipt():
    class _Unavailable(_Authority):
        async def handle(self, event):
            self.calls.append(event)
            return ContinuousEvalReport(
                run=None, result=None, baseline=None, alert=None,
                status="baseline_write_failed", error="baseline_write_failed")

    authority = _Unavailable()
    consumer = _consumer(authority)
    nacks = []
    with pytest.raises(EvalTriggerError, match="authority_not_stable"):
        await consumer.consume(_envelope(), ack=lambda _v: pytest.fail("must not ack"),
                               nack=nacks.append)

    assert nacks[0].retryable is True
    assert nacks[0].code == "authority_not_stable"
    assert len(authority.calls) == 1


@pytest.mark.asyncio
async def test_stable_report_without_registry_readback_never_acks_or_caches():
    class _NonDurableScope(_ScopeAuthority):
        def persist(self, **_kwargs):
            return None

    authority, scope = _Authority(), _NonDurableScope()
    consumer = _consumer(authority, scope)
    acks, first_nacks, retry_nacks = [], [], []

    with pytest.raises(EvalTriggerError, match="^registry_durable_receipt_missing$"):
        await consumer.consume(_envelope(), ack=acks.append, nack=first_nacks.append)
    assert acks == []
    assert len(authority.calls) == 1
    assert consumer._receipts == {}
    assert first_nacks[0].retryable is True

    # The same consumer must not recover a delivery from a report-only
    # in-memory receipt: it has to ask the Registry again and remains closed.
    with pytest.raises(EvalTriggerError, match="^registry_durable_receipt_missing$"):
        await consumer.consume(_envelope(), ack=acks.append, nack=retry_nacks.append)
    assert acks == []
    assert len(authority.calls) == 2
    assert consumer._receipts == {}
    assert retry_nacks[0].retryable is True


@pytest.mark.asyncio
@pytest.mark.parametrize(("field", "value"), [
    ("status", "insufficient_baseline"),
    ("run_id", "different-run"),
])
async def test_durable_receipt_must_match_stable_report_before_ack(field, value):
    class _MismatchedScope(_ScopeAuthority):
        def persist(self, **kwargs):
            super().persist(**kwargs)
            self.receipts[kwargs["event"].event_id][field] = value

    authority, scope = _Authority(), _MismatchedScope()
    consumer = _consumer(authority, scope)
    acks, nacks = [], []

    with pytest.raises(EvalTriggerError, match="^authority_durable_receipt_mismatch$"):
        await consumer.consume(_envelope(), ack=acks.append, nack=nacks.append)

    assert len(authority.calls) == 1
    assert acks == []
    assert consumer._receipts == {}
    assert nacks[0].code == "authority_durable_receipt_mismatch"
    assert nacks[0].retryable is False


@pytest.mark.asyncio
async def test_ack_failed_same_consumer_revalidates_registry_before_reack():
    authority, scope = _Authority(), _ScopeAuthority()
    consumer = _consumer(authority, scope)
    nacks = []

    def broken_ack(_receipt):
        raise RuntimeError("broker token=do-not-leak")

    with pytest.raises(EvalTriggerError, match="^ack_failed$"):
        await consumer.consume(_envelope(), ack=broken_ack, nack=nacks.append)
    assert nacks == []
    assert len(authority.calls) == 1
    # Simulate that the subsequent Registry read cannot prove the prior
    # commit. A cache entry alone must never be acknowledged.
    scope.receipts.clear()
    retry_nacks = []
    with pytest.raises(EvalTriggerError, match="^registry_durable_receipt_missing$"):
        await consumer.consume(_envelope(), ack=lambda _v: pytest.fail("must not ack"),
                               nack=retry_nacks.append)
    assert len(authority.calls) == 1
    assert retry_nacks[0].retryable is True


@pytest.mark.asyncio
async def test_registry_backed_service_wires_scope_receipt_and_persists_trigger_lineage(
        db_session, db_engines):
    case = EvalRegistryCase(
        tenant_id="tenant-a", case_key="aggregate", version=1,
        dataset_key="continuous", source="scheduled", domain="continuous")
    db_session.add(case)
    await db_session.flush()
    suite = await registry_repo.create_suite_version(
        db_session, suite_key="routing", version=2,
        case_refs=[("aggregate", 1)], tenant_id="tenant-a", domain="continuous")
    adapter = ContinuousEvalRegistryAdapter(
        db_session, tenant_id="tenant-a", case_key="aggregate", case_version=1)
    service = ContinuousEvalService(
        runner=lambda _event: {"score": .9, "passed": True, "sample_count": 1},
        baseline_repository=adapter, dedupe_window=timedelta(0),
        clock=lambda: datetime.fromisoformat(BASE))
    consumer = ContinuousEvalTriggerConsumer(
        continuous_eval=service, registry_scope=adapter)
    envelope = _envelope(aggregate_id=suite.id,
                         payload={**_envelope()["payload"], "suite_id": suite.id})

    receipt = await consumer.consume(envelope, ack=lambda _v: None, nack=lambda _v: None)

    assert receipt.scope == ("tenant-a", "sim", suite.id, "routing", 2)
    assert await db_session.scalar(select(func.count()).select_from(EvalRegistryRun)) == 1
    stored = await db_session.scalar(select(EvalRegistryResult))
    assert stored.evidence["trigger_lineage"] == {
        "trigger_event_id": "eval-event-1", "tenant_id": "tenant-a",
        "env": "sim", "suite_key": "routing", "suite_version": 2,
        "trigger": "scheduled", "drift_kind": "", "occurred_at": BASE,
        "trigger_source": "cron:nightly", "trigger_version": "v1",
        "trigger_schema_version": "1", "trigger_trace_id": "trace-1",
        "trigger_aggregate_type": "eval_suite",
        "trigger_aggregate_id": suite.id,
        "trigger_envelope_fingerprint": receipt.fingerprint,
    }

    # A fresh process *and database session* has no in-memory identity-map or
    # receipt. It can replay only if the Registry commit completed before ack.
    factory = async_sessionmaker(db_engines[PLATFORM], expire_on_commit=False)
    async with factory() as replay_session:
        replay_adapter = ContinuousEvalRegistryAdapter(
            replay_session, tenant_id="tenant-a", case_key="aggregate", case_version=1)
        replay_service = ContinuousEvalService(
            runner=lambda _event: pytest.fail("durable replay must not rerun"),
            baseline_repository=replay_adapter, dedupe_window=timedelta(0),
            clock=lambda: datetime.fromisoformat(BASE))
        replay_consumer = ContinuousEvalTriggerConsumer(
            continuous_eval=replay_service, registry_scope=replay_adapter)
        replay = await replay_consumer.consume(
            envelope, ack=lambda _v: None, nack=lambda _v: pytest.fail("must not nack"))
        assert await replay_session.scalar(select(func.count()).select_from(EvalRegistryRun)) == 1
        assert await replay_session.scalar(select(func.count()).select_from(EvalRegistryResult)) == 1
    assert replay == receipt

    # A changed payload with the same event id is rejected by durable Registry
    # evidence before a new session can invoke the runner or add a result.
    async with factory() as mutation_session:
        mutation_adapter = ContinuousEvalRegistryAdapter(
            mutation_session, tenant_id="tenant-a", case_key="aggregate", case_version=1)
        mutation_service = ContinuousEvalService(
            runner=lambda _event: pytest.fail("mutation must not rerun"),
            baseline_repository=mutation_adapter, dedupe_window=timedelta(0),
            clock=lambda: datetime.fromisoformat(BASE))
        mutation_consumer = ContinuousEvalTriggerConsumer(
            continuous_eval=mutation_service, registry_scope=mutation_adapter)
        payload_mutation = _envelope(
            aggregate_id=suite.id,
            payload={**_envelope()["payload"], "suite_id": suite.id,
                     "trigger_version": "v2"})
        mutation_nacks = []
        with pytest.raises(EvalTriggerError, match="event_id_payload_conflict"):
            await mutation_consumer.consume(
                payload_mutation, ack=lambda _v: pytest.fail("must not ack"),
                nack=mutation_nacks.append)
        assert mutation_nacks[0].retryable is False
        assert await mutation_session.scalar(select(func.count()).select_from(EvalRegistryRun)) == 1
        assert await mutation_session.scalar(select(func.count()).select_from(EvalRegistryResult)) == 1


@pytest.mark.asyncio
async def test_ack_failure_is_stable_not_nacked_and_durable_replay_does_not_rerun(
        db_session, db_engines):
    case = EvalRegistryCase(
        tenant_id="tenant-a", case_key="aggregate", version=1,
        dataset_key="continuous", source="scheduled", domain="continuous")
    db_session.add(case)
    await db_session.flush()
    suite = await registry_repo.create_suite_version(
        db_session, suite_key="routing", version=2,
        case_refs=[("aggregate", 1)], tenant_id="tenant-a", domain="continuous")
    adapter = ContinuousEvalRegistryAdapter(
        db_session, tenant_id="tenant-a", case_key="aggregate", case_version=1)
    service = ContinuousEvalService(
        runner=lambda _event: {"score": .9, "passed": True, "sample_count": 1},
        baseline_repository=adapter, dedupe_window=timedelta(0),
        clock=lambda: datetime.fromisoformat(BASE))
    consumer = ContinuousEvalTriggerConsumer(continuous_eval=service, registry_scope=adapter)
    envelope = _envelope(event_id="ack-failure", trace_id="ack-trace", aggregate_id=suite.id,
                         payload={**_envelope()["payload"], "suite_id": suite.id})
    nacks = []

    def broken_ack(_receipt):
        raise RuntimeError("broker token=do-not-leak")

    with pytest.raises(EvalTriggerError, match="^ack_failed$") as exc_info:
        await consumer.consume(envelope, ack=broken_ack, nack=nacks.append)
    assert str(exc_info.value) == "ack_failed"
    assert "do-not-leak" not in str(exc_info.value)
    assert nacks == []
    assert await db_session.scalar(select(func.count()).select_from(EvalRegistryRun)) == 1

    factory = async_sessionmaker(db_engines[PLATFORM], expire_on_commit=False)
    async with factory() as replay_session:
        replay_adapter = ContinuousEvalRegistryAdapter(
            replay_session, tenant_id="tenant-a", case_key="aggregate", case_version=1)
        replay_service = ContinuousEvalService(
            runner=lambda _event: pytest.fail("ack retry must not rerun authority"),
            baseline_repository=replay_adapter, dedupe_window=timedelta(0),
            clock=lambda: datetime.fromisoformat(BASE))
        replay_consumer = ContinuousEvalTriggerConsumer(
            continuous_eval=replay_service, registry_scope=replay_adapter)
        acked = []
        receipt = await replay_consumer.consume(envelope, ack=acked.append,
                                                 nack=lambda _v: pytest.fail("must not nack"))
        assert acked == [receipt]
        assert await replay_session.scalar(select(func.count()).select_from(EvalRegistryRun)) == 1
