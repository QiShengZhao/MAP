"""3G0 continuous evaluation -> authoritative EvalRegistry adapter."""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from agent.intelligence.continuous.eval import (
    BaselineDecision,
    ContinuousEvalService,
    EvaluationOutput,
    EvalRun,
    TriggerEvent,
)
from agent.intelligence.continuous.eval_registry import (
    ContinuousEvalRegistryAdapter,
    ContinuousEvalRegistryError,
)
from app.domain.eval_models import (
    EvalRegistryCase,
    EvalRegistryEvaluator,
    EvalRegistryResult,
    EvalRegistryRun,
)
from app.infra import eval_registry_repo as repo


pytestmark = pytest.mark.asyncio
BASE = datetime(2026, 8, 24, 12, 0, tzinfo=timezone.utc)
TENANT = "tenant-3g"


def _event(**overrides):
    value = dict(
        event_id="tick-1", tenant_id=TENANT, env="sim",
        suite_key="continuous-suite", suite_version=2, trigger="scheduled",
        occurred_at=BASE)
    value.update(overrides)
    return TriggerEvent(**value)


def _run(event, suffix="1"):
    return EvalRun(
        run_id=f"run-{suffix}", run_key=f"continuous-eval:{suffix}",
        tenant_id=event.tenant_id, env=event.env, suite_key=event.suite_key,
        suite_version=event.suite_version, trigger=event.trigger,
        trigger_event_id=event.event_id, started_at=BASE,
        lineage=event.as_lineage())


async def _scope(db_session, *, tenant=TENANT):
    case = EvalRegistryCase(
        tenant_id=tenant, case_key="aggregate", version=1,
        dataset_key="continuous", source="scheduled", domain="continuous")
    db_session.add(case)
    await db_session.flush()
    suite = await repo.create_suite_version(
        db_session, suite_key="continuous-suite", version=2,
        case_refs=[("aggregate", 1)], tenant_id=tenant,
        domain="continuous", description="continuous evaluation")
    return suite, case


def _output(score=.9, *, passed=True):
    return EvaluationOutput(score=score, passed=passed, sample_count=10,
                             metrics={"quality": score}, evidence={"source": "test"})


async def test_compare_and_record_use_suite_version_case_membership_and_baseline(db_session):
    suite, case = await _scope(db_session)
    adapter = ContinuousEvalRegistryAdapter(
        db_session, tenant_id=TENANT, case_key=case.case_key, case_version=case.version,
        minimum_baseline_count=1, regression_delta=.1)
    event = _event()
    first = await adapter.compare(event=event, run=_run(event), result=_output())
    assert first.status == "insufficient_baseline"
    assert first.baseline_count == 0
    stored = await adapter.record(
        event=event, run=_run(event), result=_output(), decision=first)
    assert stored.idempotent is False
    assert stored.run.suite_id == suite.id
    assert stored.result.case_id == case.id
    assert stored.result.tenant_id == TENANT
    assert stored.run.gate_passed is False
    assert stored.result.passed is True

    second_event = _event(event_id="tick-2")
    second = await adapter.compare(
        event=second_event, run=_run(second_event, "2"), result=_output(.85))
    assert second.status == "no_regression"
    assert second.baseline_count == 1
    assert second.baseline_score == pytest.approx(.9)
    stored_second = await adapter.record(
        event=second_event, run=_run(second_event, "2"), result=_output(.85),
        decision=second)
    assert stored_second.run.gate_passed is True
    assert stored_second.result.evidence["decision_status"] == "no_regression"


async def test_record_is_idempotent_and_payload_conflict_never_overwrites(db_session):
    await _scope(db_session)
    adapter = ContinuousEvalRegistryAdapter(
        db_session, tenant_id=TENANT, case_key="aggregate", case_version=1)
    event = _event()
    run = _run(event)
    decision = BaselineDecision(status="insufficient_baseline")
    first = await adapter.record(event=event, run=run, result=_output(), decision=decision)
    second = await adapter.record(event=event, run=run, result=_output(), decision=decision)
    assert second.idempotent is True
    assert second.run.id == first.run.id
    assert second.result.id == first.result.id
    count = (await db_session.execute(
        select(func.count()).select_from(EvalRegistryRun).where(
            EvalRegistryRun.tenant_id == TENANT))).scalar_one()
    assert count == 1
    with pytest.raises(ContinuousEvalRegistryError, match="payload_conflict"):
        await adapter.record(event=event, run=run, result=_output(.2), decision=decision)
    await db_session.refresh(first.result)
    assert first.result.soft_score == pytest.approx(.9)


async def test_scope_and_case_membership_are_fail_closed(db_session):
    await _scope(db_session)
    unrelated = EvalRegistryCase(
        tenant_id=TENANT, case_key="not-a-member", version=1,
        dataset_key="continuous", source="scheduled", domain="continuous")
    db_session.add(unrelated)
    await db_session.flush()
    missing_case = ContinuousEvalRegistryAdapter(
        db_session, tenant_id=TENANT, case_key="not-a-member", case_version=1)
    with pytest.raises(ContinuousEvalRegistryError, match="case_not_in_suite"):
        await missing_case.compare(event=_event(), run=_run(_event()), result=_output())

    other = await _scope(db_session, tenant="tenant-other")
    del other
    with pytest.raises(ContinuousEvalRegistryError, match="tenant_scope"):
        await ContinuousEvalRegistryAdapter(
            db_session, tenant_id=TENANT, case_key="aggregate", case_version=1).compare(
                event=_event(tenant_id="tenant-other"),
                run=_run(_event(tenant_id="tenant-other")), result=_output())


async def test_transaction_failure_leaves_no_partial_evaluator_run_or_result(db_session, monkeypatch):
    suite, case = await _scope(db_session)
    adapter = ContinuousEvalRegistryAdapter(
        db_session, tenant_id=TENANT, case_key=case.case_key, case_version=case.version)

    async def fail_after_run(*_args, **_kwargs):
        raise RuntimeError("db failure")

    monkeypatch.setattr(repo, "persist_result", fail_after_run)
    event = _event()
    with pytest.raises(ContinuousEvalRegistryError, match="repository_failure"):
        await adapter.record(
            event=event, run=_run(event), result=_output(),
            decision=BaselineDecision(status="insufficient_baseline"))
    assert await db_session.scalar(select(func.count()).select_from(EvalRegistryRun)) == 0
    assert await db_session.scalar(select(func.count()).select_from(EvalRegistryResult)) == 0
    assert await db_session.scalar(select(func.count()).select_from(EvalRegistryEvaluator)) == 0


async def test_gate_status_is_derived_from_decision_not_arbitrary_score(db_session):
    await _scope(db_session)
    adapter = ContinuousEvalRegistryAdapter(
        db_session, tenant_id=TENANT, case_key="aggregate", case_version=1)
    event = _event()
    result = await adapter.record(
        event=event, run=_run(event), result=_output(1.0),
        decision=BaselineDecision(status="regressed", baseline_count=2,
                                   baseline_score=.95, detail="drop"))
    assert result.run.gate_passed is False
    assert result.result.passed is True
    assert result.result.soft_score == pytest.approx(1.0)
    assert result.result.evidence["decision_status"] == "regressed"

    hard_failure = await adapter.record(
        event=_event(event_id="hard-failure"), run=_run(_event(event_id="hard-failure"), "hard"),
        result=_output(1.0, passed=False),
        decision=BaselineDecision(status="no_regression", baseline_count=2,
                                   baseline_score=.95))
    assert hard_failure.run.gate_passed is False
    assert hard_failure.result.passed is False
    assert hard_failure.result.compliance is False
    assert hard_failure.result.evidence["runner_passed"] is False


async def test_evaluator_reuses_exact_matching_config_across_scope_interleaving(db_session):
    await _scope(db_session)
    adapter = ContinuousEvalRegistryAdapter(
        db_session, tenant_id=TENANT, case_key="aggregate", case_version=1)
    decision = BaselineDecision(status="no_regression", baseline_count=1,
                                baseline_score=.8)
    sim_a = _event(event_id="sim-a")
    prod_b = _event(event_id="prod-b", env="prod")
    sim_again = _event(event_id="sim-again")
    await adapter.record(event=sim_a, run=_run(sim_a, "sim-a"),
                         result=_output(.8), decision=decision)
    await adapter.record(event=prod_b, run=_run(prod_b, "prod-b"),
                         result=_output(.8), decision=decision)
    await adapter.record(event=sim_again, run=_run(sim_again, "sim-again"),
                         result=_output(.8), decision=decision)
    count = await db_session.scalar(select(func.count()).select_from(EvalRegistryEvaluator))
    assert count == 2


async def test_continuous_service_scheduled_path_uses_real_adapter_for_compare_and_record(db_session):
    await _scope(db_session)
    adapter = ContinuousEvalRegistryAdapter(
        db_session, tenant_id=TENANT, case_key="aggregate", case_version=1,
        minimum_baseline_count=1, regression_delta=.1)
    outputs = iter((_output(.9), _output(.85)))
    times = iter((BASE, BASE.replace(minute=16)))
    service = ContinuousEvalService(
        runner=lambda _event: next(outputs), baseline_repository=adapter,
        dedupe_window=timedelta(minutes=1),
        clock=lambda: next(times))
    first = await service.handle(_event(event_id="scheduled-1"))
    second = await service.handle(_event(
        event_id="drift-2", trigger="drift", drift_kind="quality",
        occurred_at=BASE.replace(minute=16)))
    assert first.status == "insufficient_baseline"
    assert second.status == "no_regression"
    assert second.approved is True
    assert await db_session.scalar(select(func.count()).select_from(EvalRegistryRun)) == 2
