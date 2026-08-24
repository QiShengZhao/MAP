"""3F local composition root: paced Signal -> OPE -> gate -> 3D draft only."""
from dataclasses import replace
from datetime import datetime, timezone

import pytest

from agent.engine.contracts import EvalSuite
from agent.intelligence.dataset.publication import DatasetBuildPublicationReceipt
from agent.intelligence.policy.local_orchestration import (
    LocalPolicyLearningOrchestrator,
    LocalPolicyOrchestrationConflict,
    LocalPolicyPipelineFactory,
    PolicyLearningPacingReceipt,
    RewardSignalInjection,
)
from agent.intelligence.policy.shadow_adapter import (
    ExperimentServiceShadowAuthority,
    PolicyShadowAdapter,
)
from agent.intelligence.policy.signal_adapter import RedisDataAPISignalFeatureAdapter
from agent.intelligence.policy.tool_policy_optimizer import (
    ToolPolicyOptimizationReport,
    ToolPolicyOptimizationRequest,
    ToolPolicyOptimizer,
)


TENANT = "tenant-local-policy"


class _DataAPI:
    def query(self, _metric, *, tenant_id, env, limit=1):
        return {"schema_version": 1, "metric": _metric, "tenant_id": tenant_id,
                "env": env, "value": 1.0}


class _Pacing:
    def __init__(self, approved):
        self.approved = approved
        self.calls = 0

    async def reserve_policy_learning(self, request):
        self.calls += 1
        return PolicyLearningPacingReceipt(
            approved=self.approved, tenant_id=request.tenant_id, env=request.env,
            idempotency_key=request.idempotency_key, policy_version=request.policy_version,
            replay_fingerprint=request.replay_fingerprint,
            reason="ok" if self.approved else "weekly_cap")


def _request(*, request_id="local-policy-1"):
    receipt = DatasetBuildPublicationReceipt(
        request_id="publication-1", request_fingerprint="a" * 64,
        tenant_id=TENANT, env="sim", dataset_id="tool-use-local",
        dataset_version_id="tool-use-local-v1", version=1, manifest_hash="b" * 64,
        object_bucket="map-datasets",
        object_key=f"datasets/{TENANT}/sim/tool-use-local/v1.parquet",
        content_sha256="c" * 64, row_count=1, training_eligible=True,
        completed=True, published_at="2026-08-24T00:00:00+00:00")
    return ToolPolicyOptimizationRequest(
        request_id=request_id, tenant_id=TENANT, env="sim", actor_id="operator",
        policy_version="7", dataset_receipt=receipt,
        action_allowlist=("change", "keep"), replay_events=({
            "tenant_id": TENANT, "env": "sim", "context": {"x": 1},
            "action": "keep", "reward": 1.0, "propensity": .5,
            "safety": 1.0, "cost": 0.0, "latency": 1.0,
        },), minimum_safety=.8, maximum_cost=1.0)


def _factory():
    signal = RedisDataAPISignalFeatureAdapter(
        tenant_id=TENANT, env="sim", metrics=("signal.x",), redis_client=None,
        data_api=_DataAPI())
    shadow = PolicyShadowAdapter(ExperimentServiceShadowAuthority(object()), mode="simulation")
    return LocalPolicyPipelineFactory(
        signal_adapter=signal,
        baseline_policy={"tenant_id": TENANT, "env": "sim",
                         "actions": ("change", "keep"), "change": .5, "keep": .5},
        shadow_adapter=shadow, seed=7, minimum_samples=1), signal


def _optimizer(factory):
    return ToolPolicyOptimizer(
        dataset_authority=object(), pipeline_factory=factory,
        human_review_authority=None, allowed_actions=("change", "keep"),
        candidate_session=object(),
        canonical_suite=EvalSuite(id="local-gate", cases=(), baseline_score=0.0),
        canonical_decider=lambda _snapshot: None,
        clock=lambda: datetime(2026, 8, 24, tzinfo=timezone.utc))


def test_factory_binds_registered_signal_adapter_to_each_scoped_pipeline():
    factory, signal = _factory()

    pipeline = factory(type("Gate", (), {"request": _request()})())

    assert pipeline.bandit.feature_adapter is signal
    assert pipeline.bandit.tenant_id == TENANT
    assert pipeline.bandit.env == "sim"
    assert pipeline.learning_enabled is True


async def test_pacing_rejection_stops_before_optimizer_or_reward_consumption():
    factory, _signal = _factory()
    optimizer = _optimizer(factory)
    called = False

    async def unexpected(_request):
        nonlocal called
        called = True
        raise AssertionError("optimizer must not run before pacing")

    optimizer.run = unexpected
    reward_model, process_reward = object(), object()
    orchestrator = LocalPolicyLearningOrchestrator(
        optimizer=optimizer, pipeline_factory=factory, pacing_authority=_Pacing(False),
        reward_injection=RewardSignalInjection(reward_model, process_reward))

    report = await orchestrator.run(_request())

    assert called is False
    assert report.blocked_reason == "policy_learning_pacing_rejected"
    assert report.tool_policy is None and report.serving_started is False
    assert report.reward_injection == {
        "reward_model": "injected_not_consumed",
        "process_reward": "injected_not_consumed",
        "training_consumed": False,
    }


async def test_approved_pacing_only_propagates_a_draft_report_and_is_idempotent():
    factory, _signal = _factory()
    optimizer = _optimizer(factory)
    calls = 0

    async def completed(request):
        nonlocal calls
        calls += 1
        return ToolPolicyOptimizationReport(
            request_id=request.request_id, tenant_id=request.tenant_id, env=request.env,
            candidate_id="candidate-1", offline_evaluated=True, gate_passed=True,
            human_reviewed=True, shadow_draft_submitted=True, shadow_observed=False,
            serving_started=False, blocked_reason="shadow_draft_pending_observation",
            lineage={}, evidence={})

    optimizer.run = completed
    orchestrator = LocalPolicyLearningOrchestrator(
        optimizer=optimizer, pipeline_factory=factory, pacing_authority=_Pacing(True))
    request = _request()

    first = await orchestrator.run(request)
    second = await orchestrator.run(request)

    assert first is second and calls == 1
    assert first.shadow_draft_submitted is True
    assert first.shadow_observed is False and first.serving_started is False
    with pytest.raises(LocalPolicyOrchestrationConflict):
        await orchestrator.run(replace(request, maximum_cost=2.0))
