"""3F -> 3D policy shadow submission is authority-bound and fail-closed."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone

import pytest
from sqlalchemy import func, select

from app.domain.intelligence_models import Experiment
from app.domain.optimization_models import OptimizationCandidateRecord
from agent.intelligence.policy.bandit import ContextualBandit
from agent.intelligence.policy.shadow_adapter import (
    ExperimentServiceShadowAuthority,
    PolicyShadowAdapter,
)
from agent.intelligence.policy.pipeline import PolicyPipeline


class _Signals:
    version = "shadow-signals-v1"

    def features(self, context):
        return {"x": float(context["x"]), "bias": 1.0}


def _bandit(env="sim"):
    return ContextualBandit(
        tenant_id="tenant-shadow", env=env, actions=("keep", "change"),
        feature_adapter=_Signals(), seed=7, policy_version=2,
        epsilon=0.1, learning_rate=0.05)


def _events(env="sim", n=6):
    return [{
        "tenant_id": "tenant-shadow", "env": env, "context": {"x": index % 2},
        "action": "keep" if index % 2 == 0 else "change",
        "reward": 1.0 if index % 2 == 0 else .4, "propensity": .5,
        "safety": .9, "cost": 1.0, "latency": 20.0,
    } for index in range(n)]


def _candidate_row(candidate_id):
    return OptimizationCandidateRecord(
        id=candidate_id, tenant_id="tenant-shadow", job_id="shadow-job",
        candidate_key=candidate_id, change_type="model", rsi_level="L-A",
        target="contextual-policy:tenant-shadow:2", params={"policy_version": "2"},
        payload={}, status="evaluated")


def _policy(_context):
    return {"keep": .5, "change": .5}


@pytest.mark.asyncio
async def test_pipeline_submits_existing_3d_draft_but_never_claims_shadow_passed(db_session):
    """SQLite proves the adapter calls the existing Experiment Service authority."""
    candidate_id = "bandit:tenant-shadow:2:shadow-1"
    db_session.add(_candidate_row(candidate_id))
    await db_session.flush()
    adapter = PolicyShadowAdapter(
        ExperimentServiceShadowAuthority(db_session), mode="simulation")
    pipeline = PolicyPipeline(
        _bandit(), baseline_policy=_policy,
        gate_adapter=lambda _candidate: {"approved": True}, shadow_adapter=adapter,
        minimum_samples=3, learning_enabled=True)

    report = await pipeline.run(_events(), idempotency_key="shadow-1",
                                candidate_policy=_policy)

    assert report.gate_passed is True
    assert report.shadow_passed is False
    assert report.approved is False
    assert report.blocked_reason == "shadow_rejected"
    assert report.shadow_report["submitted"] is True
    assert report.shadow_report["reason"] == "shadow_submitted_pending_observation"
    assert report.serving_started is False

    experiment = await db_session.scalar(select(Experiment).where(
        Experiment.tenant_id == "tenant-shadow"))
    assert experiment is not None
    assert experiment.env == "sim" and experiment.mode == "simulation"
    assert experiment.status == "draft"
    assert experiment.candidate_id == candidate_id
    assert experiment.traffic_policy["serving_enabled"] is False
    assert experiment.traffic_policy["shadow_only"] is True
    submission = experiment.traffic_policy["shadow_submission"]
    assert submission == {
        "tenant_id": "tenant-shadow", "env": "sim", "candidate_id": candidate_id,
        "policy_version": "2", "idempotency_key": "shadow-1",
        "suite_id": "policy_pipeline", "suite_key": "policy_pipeline",
        "lineage_id": report.lineage["lineage_id"],
        "replay_fingerprint": report.lineage["replay_fingerprint"],
        "mode": "simulation",
        "approval_ref": "", "approver_id": "", "approver_role": "", "reviewed_at": "",
    }
    receipt = report.shadow_report["receipt"]
    assert receipt["experiment_id"] == experiment.id
    assert {key: receipt[key] for key in submission} == submission

    # A retry traverses the durable idempotency slot and does not add a draft.
    retry = await adapter(candidate=report.candidate, events=(), report=report)
    assert retry["submitted"] is True
    assert await db_session.scalar(select(func.count()).select_from(Experiment)) == 1


@pytest.mark.asyncio
async def test_idempotency_conflict_is_rejected_before_existing_experiment_mutation(db_session):
    candidate_id = "bandit:tenant-shadow:2:conflict"
    db_session.add(_candidate_row(candidate_id))
    await db_session.flush()
    adapter = PolicyShadowAdapter(ExperimentServiceShadowAuthority(db_session), mode="simulation")
    pipeline = PolicyPipeline(
        _bandit(), baseline_policy=_policy, gate_adapter=lambda _: {"approved": True},
        shadow_adapter=adapter, minimum_samples=3, learning_enabled=True)
    report = await pipeline.run(_events(), idempotency_key="conflict",
                                candidate_policy=_policy)
    assert report.shadow_report["submitted"] is True
    original = await db_session.scalar(select(Experiment))
    conflicting = replace(report, lineage={
        **report.lineage, "lineage_id": "different-lineage-id"})

    result = await adapter(candidate=report.candidate, events=(), report=conflicting)
    assert result == {"passed": False, "submitted": False,
                      "reason": "shadow_authority_receipt_invalid"}
    current = await db_session.scalar(select(Experiment))
    assert current.id == original.id
    assert current.traffic_policy["shadow_submission"]["lineage_id"] == report.lineage["lineage_id"]
    assert await db_session.scalar(select(func.count()).select_from(Experiment)) == 1


@pytest.mark.asyncio
async def test_missing_authority_and_unreviewed_prod_both_fail_closed_without_submission():
    missing = PolicyShadowAdapter(None)
    prod = PolicyShadowAdapter(object(), mode="shadow")
    pipeline = PolicyPipeline(
        _bandit(), baseline_policy=_policy, gate_adapter=lambda _: {"approved": True},
        shadow_adapter=missing, minimum_samples=3, learning_enabled=True)
    report = await pipeline.run(_events(), idempotency_key="no-authority",
                                candidate_policy=_policy)
    assert report.shadow_report == {"passed": False, "submitted": False,
                                    "reason": "shadow_authority_missing"}

    prod_pipeline = PolicyPipeline(
        _bandit("prod"), baseline_policy=_policy,
        gate_adapter=lambda _: {"approved": True}, shadow_adapter=prod,
        minimum_samples=3, learning_enabled=True)
    prod_report = await prod_pipeline.run(_events("prod"), idempotency_key="prod-review",
                                          candidate_policy=_policy)
    assert prod_report.shadow_report == {"passed": False, "submitted": False,
                                         "reason": "prod_shadow_requires_human_review"}


@pytest.mark.asyncio
async def test_mismatched_authority_receipt_is_rejected_without_exposing_scope_values():
    class _ExtraFieldAuthority:
        def submit_shadow(self, request):
            return {
                **request.as_dict(), "experiment_id": "experiment-1",
                "status": "draft", "secret_token": "do-not-leak",
            }

    pipeline = PolicyPipeline(
        _bandit(), baseline_policy=_policy, gate_adapter=lambda _: {"approved": True},
        shadow_adapter=PolicyShadowAdapter(_ExtraFieldAuthority()),
        minimum_samples=3, learning_enabled=True)
    report = await pipeline.run(_events(), idempotency_key="wrong-receipt",
                                candidate_policy=_policy)
    assert report.shadow_report == {"passed": False, "submitted": False,
                                    "reason": "shadow_authority_receipt_invalid"}
    assert "do-not-leak" not in repr(report.as_dict())


@pytest.mark.asyncio
async def test_approved_prod_review_is_persisted_in_existing_3d_draft(db_session):
    class _ReviewAuthority:
        def approve_shadow(self, request):
            return {
                "approved": True, **request.as_dict(), "approval_ref": "review-42",
                "approver_id": "admin-7", "approver_role": "platform_admin",
                "reviewed_at": "2026-08-24T09:15:00+00:00",
            }

    candidate_id = "bandit:tenant-shadow:2:prod-approved"
    db_session.add(_candidate_row(candidate_id))
    await db_session.flush()
    adapter = PolicyShadowAdapter(
        ExperimentServiceShadowAuthority(db_session), mode="shadow",
        prod_review_authority=_ReviewAuthority(),
        clock=lambda: datetime(2026, 8, 24, 9, 20, tzinfo=timezone.utc))
    pipeline = PolicyPipeline(
        _bandit("prod"), baseline_policy=_policy,
        gate_adapter=lambda _: {"approved": True}, shadow_adapter=adapter,
        minimum_samples=3, learning_enabled=True)
    report = await pipeline.run(_events("prod"), idempotency_key="prod-approved",
                                candidate_policy=_policy)
    assert report.shadow_passed is False
    assert report.shadow_report["submitted"] is True
    experiment = await db_session.scalar(select(Experiment))
    assert experiment.env == "prod" and experiment.mode == "shadow"
    assert experiment.status == "draft"
    assert experiment.traffic_policy["shadow_submission"].get("approval_ref") == "review-42"
    assert experiment.traffic_policy["shadow_submission"].get("approver_id") == "admin-7"
    assert experiment.traffic_policy["shadow_submission"].get("approver_role") == "platform_admin"
    assert experiment.traffic_policy["shadow_submission"].get("reviewed_at") == "2026-08-24T09:15:00+00:00"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ("role", "missing", "extra"))
async def test_prod_review_receipt_requires_exact_schema_and_allowed_role(kind):
    class _BadReviewAuthority:
        def approve_shadow(self, request):
            value = {
                "approved": True, **request.as_dict(), "approval_ref": "review-1",
                "approver_id": "admin-1", "approver_role": "tenant_admin",
                "reviewed_at": datetime.now(timezone.utc).isoformat(),
            }
            if kind == "role":
                value["approver_role"] = "untrusted_operator"
            elif kind == "missing":
                value.pop("reviewed_at")
            else:
                value["secret_token"] = "do-not-leak"
            return value

    pipeline = PolicyPipeline(
        _bandit("prod"), baseline_policy=_policy,
        gate_adapter=lambda _: {"approved": True},
        shadow_adapter=PolicyShadowAdapter(
            object(), mode="shadow", prod_review_authority=_BadReviewAuthority()),
        minimum_samples=3, learning_enabled=True)
    report = await pipeline.run(_events("prod"), idempotency_key=f"bad-review-{kind}",
                                candidate_policy=_policy)
    assert report.shadow_report == {"passed": False, "submitted": False,
                                    "reason": "prod_shadow_review_rejected"}
    assert "do-not-leak" not in repr(report.as_dict())


@pytest.mark.parametrize("roles", (
    "tenant_admin", {"untrusted_operator"},
    frozenset({"tenant_admin", "untrusted_operator"}),
))
def test_prod_reviewer_role_configuration_is_a_safe_nonempty_set(roles):
    with pytest.raises(ValueError, match="reviewer roles"):
        PolicyShadowAdapter(object(), allowed_prod_reviewer_roles=roles)


@pytest.mark.parametrize("max_age", (True, 0, -1, float("inf"), float("nan")))
def test_prod_review_max_age_rejects_nonpositive_boolean_and_nonfinite_values(max_age):
    with pytest.raises(ValueError, match="max age"):
        PolicyShadowAdapter(object(), review_max_age=max_age)


@pytest.mark.asyncio
@pytest.mark.parametrize("reviewed_at", (
    "2026-08-24T11:58:59+00:00",  # older than the injected 60-second TTL
    "2026-08-24T12:05:01+00:00",  # more than five minutes ahead
))
async def test_prod_review_receipt_rejects_stale_and_future_replay(reviewed_at):
    class _TimedReviewAuthority:
        def approve_shadow(self, request):
            return {
                "approved": True, **request.as_dict(), "approval_ref": "review-time",
                "approver_id": "admin-1", "approver_role": "tenant_admin",
                "reviewed_at": reviewed_at,
            }

    now = datetime(2026, 8, 24, 12, 0, tzinfo=timezone.utc)
    pipeline = PolicyPipeline(
        _bandit("prod"), baseline_policy=_policy,
        gate_adapter=lambda _: {"approved": True},
        shadow_adapter=PolicyShadowAdapter(
            object(), mode="shadow", prod_review_authority=_TimedReviewAuthority(),
            clock=lambda: now, review_max_age=60),
        minimum_samples=3, learning_enabled=True)
    report = await pipeline.run(_events("prod"), idempotency_key=f"review-time-{reviewed_at}",
                                candidate_policy=_policy)
    assert report.shadow_report == {"passed": False, "submitted": False,
                                    "reason": "prod_shadow_review_rejected"}
