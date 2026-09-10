"""Governed model-route policy persistence, runtime use and rollback."""
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from agent.engine.eval.change_gate import (
    ChangeDescriptor,
    ChangeGateReport,
    ChangeType,
)
from agent.engine.rsi.levels import SelfImproveLevel
from agent.engine.rsi.optimization_job import (
    CandidateEvaluation,
    HumanConfirmation,
    OptimizationCandidate,
    OptimizationJob,
    OptimizationObjective,
    SearchSpace,
)
from app.domain.model_registry_models import (
    ModelProvider,
    ModelRoutePolicy,
)
from app.domain.optimization_models import OptimizationCandidateRecord
from app.infra.model_registry_adapter import (
    ModelRoutePolicyUnavailable,
    RegistryModelResolver,
)
from app.infra.model_route_rollout import (
    ModelRouteRolloutError,
    apply_gated_route_job,
    rollback_route_policy,
)
from app.runtime.model_router import AllProvidersFailed, ModelRouter


TENANT = "tenant-route"
ENV = "sim"
TARGET = "commerce.default"


def _job(job_id: str, weights: dict[str, float], *, applied: bool = True,
         confirmed: bool = True,
         target: str = TARGET) -> OptimizationJob:
    import json

    encoded = json.dumps(weights, sort_keys=True, separators=(",", ":"))
    space = SearchSpace(choices={"route_weights": (encoded,)})
    descriptor = ChangeDescriptor(
        change_type=ChangeType.MODEL,
        rsi_level=SelfImproveLevel.L_A,
        target=target,
        description="governed provider-weight rollout",
    )
    candidate = OptimizationCandidate(
        candidate_id=f"{target}:{job_id}",
        descriptor=descriptor,
        search_space=space,
        params={"route_weights": encoded},
        payload={"weights": weights, "objective": 0.8},
    )
    job = OptimizationJob(
        job_id=job_id,
        kind="l_a_model_route",
        objective=OptimizationObjective(
            metric="route_objective", direction="maximize"),
        search_space=space,
    )
    job.start_search()
    job.add_candidate(candidate)
    job.record_evaluation(
        candidate.candidate_id, CandidateEvaluation(score=0.8, reward=0))
    job.mark_evaluated()
    job.rank()
    if applied:
        job.mark_applied(
            candidate.candidate_id,
            gate_report=ChangeGateReport(
                approved=True,
                reason="approved",
                descriptor=descriptor,
                eval_report=SimpleNamespace(gate_passed=True),
            ),
            confirmation=HumanConfirmation(
                confirmed_by="operator@example.test",
                confirmed_at="2026-08-31T10:00:00+00:00",
                actor_role="platform_operator",
                note="approve provider-weight rollout",
            ) if confirmed else None,
        )
    job.close()
    return job


async def _providers(db_session):
    db_session.add_all([
        ModelProvider(
            tenant_id=TENANT, env=ENV, name="provider-a",
            provider_type="openai", config={"secret_ref": "secret://a"}),
        ModelProvider(
            tenant_id=TENANT, env=ENV, name="provider-b",
            provider_type="openai", config={"secret_ref": "secret://b"}),
    ])
    await db_session.commit()


async def test_gated_policy_is_atomic_versioned_idempotent_and_rollbackable(
        db_session):
    await _providers(db_session)

    first_job = _job("route-job-1", {"provider-a": 8, "provider-b": 2})
    first = await apply_gated_route_job(
        db_session, first_job, tenant_id=TENANT, env=ENV)
    assert first.version == 1
    assert first.weights == {"provider-a": 0.8, "provider-b": 0.2}
    assert first.status == "active"

    replay = await apply_gated_route_job(
        db_session, first_job, tenant_id=TENANT, env=ENV)
    assert replay.id == first.id
    assert len((await db_session.scalars(select(ModelRoutePolicy))).all()) == 1
    candidate = await db_session.scalar(select(OptimizationCandidateRecord).where(
        OptimizationCandidateRecord.job_id == first_job.job_id))
    assert candidate is not None
    assert candidate.applied is True
    assert candidate.apply_audit["gate"]["approved"] is True
    assert candidate.apply_audit["candidate_digest"] == (
        first.lineage["candidate_digest"])

    second = await apply_gated_route_job(
        db_session,
        _job("route-job-2", {"provider-a": 1, "provider-b": 9}),
        tenant_id=TENANT,
        env=ENV,
    )
    assert second.version == 2
    assert second.previous_policy_id == first.id
    await db_session.refresh(first)
    assert first.status == "superseded"

    rolled_back = await rollback_route_policy(
        db_session,
        tenant_id=TENANT,
        env=ENV,
        target=TARGET,
        expected_active_policy_id=second.id,
        idempotency_key="incident-42",
        actor="platform-operator",
        reason="provider-b elevated errors",
    )
    assert rolled_back.version == 3
    assert rolled_back.operation == "rollback"
    assert rolled_back.weights == first.weights
    assert rolled_back.lineage["restored_policy_id"] == first.id
    rollback_replay = await rollback_route_policy(
        db_session,
        tenant_id=TENANT,
        env=ENV,
        target=TARGET,
        expected_active_policy_id=second.id,
        idempotency_key="incident-42",
        actor="platform-operator",
        reason="provider-b elevated errors",
    )
    assert rollback_replay.id == rolled_back.id

    @asynccontextmanager
    async def factory():
        yield db_session

    resolved = await RegistryModelResolver(
        factory, tenant_id=TENANT, env=ENV).resolve_route_policy(TARGET)
    assert resolved == {
        "policy_id": rolled_back.id,
        "version": 3,
        "weights": first.weights,
    }


async def test_rollout_rejects_ungated_unknown_or_noop_candidate(db_session):
    await _providers(db_session)
    with pytest.raises(ModelRouteRolloutError, match="exactly one applied"):
        await apply_gated_route_job(
            db_session,
            _job("route-ungated", {"provider-a": 1}, applied=False),
            tenant_id=TENANT,
            env=ENV,
        )
    with pytest.raises(ModelRouteRolloutError, match="human confirmation"):
        await apply_gated_route_job(
            db_session,
            _job("route-unconfirmed", {"provider-a": 1}, confirmed=False),
            tenant_id=TENANT,
            env=ENV,
        )
    with pytest.raises(ModelRouteRolloutError, match="unknown provider"):
        await apply_gated_route_job(
            db_session,
            _job("route-unknown", {"provider-missing": 1}),
            tenant_id=TENANT,
            env=ENV,
        )
    await apply_gated_route_job(
        db_session,
        _job("route-base", {"provider-a": 1, "provider-b": 1}),
        tenant_id=TENANT,
        env=ENV,
    )
    with pytest.raises(ModelRouteRolloutError, match="identical"):
        await apply_gated_route_job(
            db_session,
            _job("route-noop", {"provider-a": 5, "provider-b": 5}),
            tenant_id=TENANT,
            env=ENV,
        )


async def test_route_policy_history_rejects_rewrite_and_delete(db_session):
    await _providers(db_session)
    policy = await apply_gated_route_job(
        db_session,
        _job("route-immutable", {"provider-a": 1}),
        tenant_id=TENANT,
        env=ENV,
    )
    policy_id = policy.id
    policy.weights = {"provider-a": 0.5, "provider-b": 0.5}
    with pytest.raises(ValueError, match="history is immutable"):
        await db_session.flush()
    await db_session.rollback()

    policy = await db_session.get(ModelRoutePolicy, policy_id)
    await db_session.delete(policy)
    with pytest.raises(ValueError, match="cannot be deleted"):
        await db_session.flush()


class _Breaker:
    def allow(self):
        return True


class _Adapter:
    def __init__(self, name: str, priority: int):
        self.cfg = SimpleNamespace(name=name, priority=priority)
        self.breaker = _Breaker()

    def supports(self, _model):
        return True


class _RouteRegistry:
    def __init__(self, policy=None, error: Exception | None = None):
        self.policy = policy
        self.error = error

    async def resolve_route_policy(self, _target, **_scope):
        if self.error:
            raise self.error
        return self.policy


@pytest.mark.asyncio
async def test_router_consumes_policy_and_policy_failure_is_fail_closed(
        monkeypatch):
    from app.config import settings
    from app.runtime import model_router as router_module

    monkeypatch.setattr(settings, "MODEL_ROUTE_POLICY_ENABLED", True)
    monkeypatch.setattr(settings, "ROUTE_STRATEGY", "priority")
    monkeypatch.setattr(router_module.random, "random", lambda: 0.95)
    router = ModelRouter.__new__(ModelRouter)
    router.adapters = [_Adapter("provider-a", 1), _Adapter("provider-b", 2)]
    router.registry = _RouteRegistry({
        "policy_id": "policy-1", "version": 1,
        "weights": {"provider-a": 0.8, "provider-b": 0.2},
    })

    candidates = await router._candidates(
        "gpt", [], route_target=TARGET, tenant_id=TENANT, env=ENV)
    assert [adapter.cfg.name for adapter in candidates] == [
        "provider-b", "provider-a"]

    router.registry = _RouteRegistry(error=RuntimeError("registry offline"))
    with pytest.raises(ModelRoutePolicyUnavailable, match="resolution failed"):
        await router._candidates(
            "gpt", [], route_target=TARGET, tenant_id=TENANT, env=ENV)

    router.registry = _RouteRegistry({
        "policy_id": "policy-2", "version": 2,
        "weights": {"provider-missing": 1.0},
    })
    with pytest.raises(AllProvidersFailed, match="no eligible provider"):
        await router._candidates(
            "gpt", [], route_target=TARGET, tenant_id=TENANT, env=ENV)
