"""3D2 execution contracts plus one persistence-service handshake.

The runtime tests intentionally use no database.  The last test proves that a
variant selected by the core Experiment Service can be consumed as the arm
identity used by the execution layer without inventing a second assignment
record or metric definition.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from thor.domain.metric_models import MetricSpec
from thor.intelligence.experiment.analysis import (
    ABAnalyzer,
    GuardrailRule,
    InMemoryReportRegistry,
)
from thor.intelligence.experiment.mab import MABContractError, MABRouter
from thor.intelligence.experiment.rollout import (
    RolloutGate,
    RolloutStateMachine,
    RolloutTransitionError,
)
from thor.intelligence.experiment.service import assign_unit, create_experiment
from thor.intelligence.experiment.shadow import ShadowLedger


def test_shadow_ledger_aggregates_decision_and_counterfactual_outcomes():
    sink: list[dict] = []
    ledger = ShadowLedger(sink=sink.append)
    ledger.record(
        experiment_id="exp-shadow", tenant_id="tenant-a", env="prod",
        unit_id="u1", candidate_id="cand-1", production_decision="old",
        shadow_decision="new", production_outcome=10,
        counterfactual_outcome=13)
    ledger.record(
        experiment_id="exp-shadow", tenant_id="tenant-a", env="prod",
        unit_id="u2", candidate_id="cand-1", production_decision="old",
        shadow_decision="old", production_outcome=8,
        counterfactual_outcome=8)

    stats = ledger.stats(experiment_id="exp-shadow", tenant_id="tenant-a",
                         env="prod")
    assert stats.sample_count == 2
    assert stats.mismatch_count == 1
    assert stats.match_rate == 0.5
    assert stats.counterfactual_delta_mean == 1.5
    assert [row["kind"] for row in sink] == [
        "experiment.shadow_decision", "experiment.shadow_decision"]


def test_rollout_is_four_state_no_skip_and_requires_two_observation_windows():
    machine = RolloutStateMachine(
        rollout_id="roll-1", candidate_id="cand-1",
        observation_window_sec=10, env="sim")
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    good = RolloutGate(True, True, True)
    with pytest.raises(RolloutTransitionError, match="skip"):
        machine.advance(good, target_stage="canary", at=base)
    assert machine.stage == "sim"

    machine.advance(good, at=base)
    assert machine.stage == "prod_shadow"
    with pytest.raises(RolloutTransitionError, match="2x"):
        machine.advance(good, at=base + timedelta(seconds=19))
    machine.advance(good, at=base + timedelta(seconds=20))
    machine.advance(good, at=base + timedelta(seconds=40))
    assert machine.stage == "full"
    assert machine.status == "completed"
    assert [e.to_stage for e in machine.replay()] == [
        "prod_shadow", "canary", "full"]


def test_ab_significance_writes_registry_report_and_stops_on_guardrail():
    registry = InMemoryReportRegistry({"gmv", "refund_rate"})
    stopped: list = []
    analyzer = ABAnalyzer(
        min_sample_size=5, metric_registry=registry,
        on_guardrail_failure=stopped.append)
    report = analyzer.analyze(
        experiment_id="exp-ab", metric_name="gmv",
        control=[0] * 20, variant=[1] * 20, env="prod",
        guardrails={GuardrailRule(
            "refund_rate", max_regression=0.05,
            higher_is_better=False): ([1] * 5, [2] * 5)})

    assert report.significant is True
    assert report.guardrails_passed is False
    assert report.stop_recommended is True
    assert report.eligible_for_promotion is False
    assert len(stopped) == 1
    assert registry.reports[0].metric_source == "metric_registry:gmv"
    assert registry.reports[0].status == "stop"


def test_mab_is_sticky_per_unit_and_updates_ewma():
    facts: list[dict] = []
    router = MABRouter(
        experiment_id="exp-mab", arms=("control", "candidate"),
        tenant_id="tenant-a", env="prod", epsilon=0, seed=3,
        sink=facts.append)
    assignment = router.assign("unit-1")
    assert router.assign("unit-1") == assignment
    observation = router.observe(assignment, 0.75)
    assert observation.reward == 0.75
    assert router.state()[assignment.arm]["count"] == 1
    assert {fact["kind"] for fact in facts} == {
        "experiment.mab.assignment", "experiment.mab.observation"}
    with pytest.raises(MABContractError, match="finite"):
        router.observe(assignment, float("nan"))


@pytest.mark.asyncio
async def test_core_service_assignment_is_consumable_by_execution(db_session):
    """ExperimentService/Repo integration: one persisted assignment is idempotent."""
    db_session.add(MetricSpec(
        name="gmv", display_name="GMV", business_definition="paid GMV",
        calc_sql="SELECT 1", dimensions=["tenant_id", "env"],
        depends_on_tables=["dws_tenant_daily"], owner="test", status="active"))
    await db_session.flush()
    experiment = await create_experiment(
        db_session, tenant_id="tenant-3d2", name="ab-1", domain="commerce",
        env="prod", unit_type="tenant_playbook", playbook_id="playbook-1",
        mode="ab", traffic_policy={"holdout_ratio": 0}, metrics=["gmv"],
        guardrails=[{"metric_name": "gmv", "healthy_direction": "up",
                     "max_degradation": 0.1}],
        variants=[{"key": "control", "is_control": True, "allocation": 0.5},
                  {"key": "candidate", "allocation": 0.5}],
        created_by="test")
    first = await assign_unit(
        db_session, experiment_id=experiment.id, tenant_id="tenant-3d2",
        unit_type="tenant_playbook", unit_key="playbook-1")
    second = await assign_unit(
        db_session, experiment_id=experiment.id, tenant_id="tenant-3d2",
        unit_type="tenant_playbook", unit_key="playbook-1")
    assert first.id == second.id
    assert first.variant_key in {"control", "candidate"}
    assert first.env == "prod"

    # The persisted service assignment is the arm identity consumed by the
    # execution evidence path; no second assignment table is invented.
    ledger = ShadowLedger()
    ledger.record(
        experiment_id=experiment.id, tenant_id="tenant-3d2", env="prod",
        unit_id="playbook-1", candidate_id="candidate-1",
        production_variant=first.variant_key,
        shadow_variant=first.variant_key,
        production_decision={"variant": first.variant_key},
        shadow_decision={"variant": first.variant_key})
    assert ledger.stats().sample_count == 1


@pytest.mark.asyncio
async def test_shadow_and_registry_report_persist_and_aggregate(db_session):
    """3D2 physical sinks write/query the independent execution tables."""
    from thor.governance.experiment_execution_repo import (
        list_reports, record_report, record_shadow, shadow_stats)
    from thor.intelligence.experiment.analysis import ABAnalyzer
    from thor.intelligence.experiment.shadow import ShadowRecord

    shadow = ShadowRecord(
        experiment_id="exp-db", tenant_id="tenant-db", env="prod",
        unit_id="unit-1", candidate_id="cand-db",
        production_decision={"value": 1}, shadow_decision={"value": 2},
        production_outcome=1, counterfactual_outcome=2)
    await record_shadow(db_session, shadow)
    await record_shadow(db_session, shadow)  # idempotent retry
    stats = await shadow_stats(db_session, experiment_id="exp-db",
                               tenant_id="tenant-db", env="prod")
    assert stats.sample_count == 1
    assert stats.counterfactual_delta_mean == 1

    report = ABAnalyzer(min_sample_size=2).analyze(
        experiment_id="exp-db", metric_name="gmv", control=[0, 0, 0, 0],
        variant=[1, 1, 1, 1], env="prod").registry_report
    assert report is not None
    await record_report(db_session, report=report, tenant_id="tenant-db")
    rows = await list_reports(db_session, experiment_id="exp-db",
                              tenant_id="tenant-db")
    assert len(rows) == 1
    assert rows[0].metric_source == "metric_registry:gmv"
