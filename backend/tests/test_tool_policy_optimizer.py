"""Tool Policy Optimization: governed receipt -> OPE -> review -> 3D draft."""
from dataclasses import replace
from datetime import datetime, timezone

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.domain.intelligence_models import Experiment
from app.domain.optimization_models import OptimizationCandidateRecord, OptimizationJobRecord
from agent.engine.contracts import EvalCase, EvalSuite, Expr, Snapshot
from agent.engine.eval import scoring
from agent.engine.eval.held_out import is_held_out
from agent.engine.eval.runner import DecisionRecord
from agent.intelligence.dataset.publication import DatasetBuildPublicationReceipt
from agent.intelligence.policy.bandit import ContextualBandit
from agent.intelligence.policy.pipeline import PolicyPipeline
from agent.intelligence.policy.shadow_adapter import (
    ExperimentServiceShadowAuthority,
    PolicyShadowAdapter,
)
from agent.intelligence.policy.tool_policy_optimizer import (
    ToolPolicyDatasetVerificationReceipt,
    ToolPolicyOptimizationConflict,
    ToolPolicyOptimizationError,
    ToolPolicyOptimizationRequest,
    ToolPolicyOptimizer,
    ToolPolicyReviewReceipt,
)


TENANT = "tenant-tool"
WHEN = datetime(2026, 8, 24, 12, tzinfo=timezone.utc)


class _Signals:
    version = "tool-policy-signals-v1"

    def features(self, context):
        return {"x": float(context["x"]), "bias": 1.0}


def _bandit():
    return ContextualBandit(
        tenant_id=TENANT, env="sim", actions=("change", "keep"),
        feature_adapter=_Signals(), seed=7, policy_version=7,
        epsilon=.1, learning_rate=.05)


def _baseline(_context):
    return {"change": .5, "keep": .5}


def _events(count=4):
    return tuple({
        "tenant_id": TENANT, "env": "sim", "context": {"x": index % 2},
        "action": "change" if index % 2 else "keep", "reward": .8,
        "propensity": .5, "safety": .9, "cost": 1.0, "latency": 20.0,
    } for index in range(count))


def _publication(*, count=4):
    return DatasetBuildPublicationReceipt(
        request_id="dataset-publication-1", request_fingerprint="a" * 64,
        tenant_id=TENANT, env="sim", dataset_id="tool-dataset",
        dataset_version_id="tool-dataset-version-1", version=1,
        manifest_hash="b" * 64, object_bucket="map-datasets",
        object_key=f"datasets/{TENANT}/sim/tool-dataset/v1.parquet",
        content_sha256="c" * 64, row_count=count, training_eligible=True,
        completed=True, published_at="2026-08-24T11:00:00+00:00")


def _request(*, request_id="tool-opt-1", minimum_safety=.8, maximum_cost=2.0,
             actions=("change", "keep"), events=None, env="sim"):
    return ToolPolicyOptimizationRequest(
        request_id=request_id, tenant_id=TENANT, env=env, actor_id="policy-operator",
        policy_version="7", dataset_receipt=_publication(count=len(events or _events())),
        action_allowlist=actions, replay_events=events or _events(),
        minimum_safety=minimum_safety, maximum_cost=maximum_cost)


class _DatasetAuthority:
    def __init__(self):
        self.calls = 0

    async def verify_tool_use_dataset(self, receipt):
        self.calls += 1
        return ToolPolicyDatasetVerificationReceipt(
            tenant_id=receipt.tenant_id, env=receipt.env, dataset_id=receipt.dataset_id,
            dataset_version_id=receipt.dataset_version_id, version=receipt.version,
            manifest_hash=receipt.manifest_hash, content_sha256=receipt.content_sha256,
            row_count=receipt.row_count, dataset_type="tool_use", frozen=True,
            verified=True, authority="dataset-registry", authority_version="v1",
            verified_at="2026-08-24T11:30:00+00:00")


class _ReviewAuthority:
    def __init__(self, *, malformed=False):
        self.calls = 0
        self.malformed = malformed

    async def review_tool_policy(self, request):
        self.calls += 1
        if self.malformed:
            return {"approved": True, "token": "do-not-leak"}
        return ToolPolicyReviewReceipt(
            request_id=request.request_id, tenant_id=request.tenant_id, env=request.env,
            actor_id=request.actor_id, dataset_id=request.dataset_id,
            dataset_version_id=request.dataset_version_id,
            dataset_version=request.dataset_version,
            dataset_manifest_hash=request.dataset_manifest_hash,
            candidate_id=request.candidate_id, policy_version=request.policy_version,
            action_allowlist=request.action_allowlist, suite_id=request.suite_id,
            suite_key=request.suite_key, lineage_id=request.lineage_id,
            replay_fingerprint=request.replay_fingerprint, approved=True,
            approval_ref="tool-review-1", reviewer_id="admin-1",
            reviewer_role="platform_admin", reviewed_at="2026-08-24T11:55:00+00:00")


def _canonical_suite(*, held_out_red=False):
    scoring.register("tool-policy-gate", lambda _case, _decision: {
        "self_consistency": 1.0, "action_efficiency": 1.0})
    ids = [f"tool-policy-gate-{index}" for index in range(64)]
    held_id = next(case_id for case_id in ids if is_held_out(case_id, .5))
    visible_id = next(case_id for case_id in ids if not is_held_out(case_id, .5))

    def case(case_id, objective):
        return EvalCase(
            id=case_id, domain="tool-policy",
            input_snapshot=Snapshot(signals={}, memory_hits=(), objective_id=objective,
                                    available_tools=("change", "keep"),
                                    playbook_id="tool-policy", playbook_version=1,
                                    clock="2026-08-24T00:00:00Z"),
            assertions=(Expr.compile("approved == 1"),),
            scoring="tool-policy-gate", n_repeats=1)
    return EvalSuite(
        id="tool-policy-canonical-gate",
        cases=(case(visible_id, "visible"), case(held_id, "held")),
        baseline_score=.5, held_out_ratio=.5), held_id


async def _canonical_decider(snapshot):
    return DecisionRecord(
        action="change", variables={"approved": 0 if snapshot.objective_id == "held-red" else 1})


def _optimizer(db_session, dataset_authority, reviewer, calls, *, held_out_red=False,
               canonical_decider=None):
    adapter = PolicyShadowAdapter(ExperimentServiceShadowAuthority(db_session), mode="simulation")

    def factory(gate):
        calls.append(True)
        return PolicyPipeline(
            _bandit(), baseline_policy=_baseline, gate_adapter=gate,
            shadow_adapter=adapter, minimum_samples=3, learning_enabled=True)

    return ToolPolicyOptimizer(
        dataset_authority=dataset_authority, pipeline_factory=factory,
        human_review_authority=reviewer, allowed_actions=("change", "keep"),
        candidate_session=db_session,
        canonical_suite=_canonical_suite(held_out_red=held_out_red)[0],
        canonical_decider=(canonical_decider or
                           (_held_out_red_decider if held_out_red else _canonical_decider)),
        clock=lambda: WHEN)


async def _held_out_red_decider(snapshot):
    return DecisionRecord(
        action="change", variables={"approved": 0 if snapshot.objective_id == "held" else 1})


async def _all_red_decider(_snapshot):
    return DecisionRecord(action="change", variables={"approved": 0})


async def test_governed_tool_use_receipt_reaches_existing_3d_simulation_draft(db_session):
    request = _request()
    dataset_authority, reviewer, factories = _DatasetAuthority(), _ReviewAuthority(), []
    optimizer = _optimizer(db_session, dataset_authority, reviewer, factories)

    report = await optimizer.run(request)

    assert report.offline_evaluated is True and report.gate_passed is True
    assert report.human_reviewed is True and report.shadow_draft_submitted is True
    assert report.shadow_observed is False and report.serving_started is False
    assert report.passed is False and report.blocked_reason == "shadow_draft_pending_observation"
    assert report.lineage["dataset_manifest_hash"] == "b" * 64
    assert report.lineage["replay_fingerprint"] != ""
    assert dataset_authority.calls == 1 and reviewer.calls == 1 and len(factories) == 1
    experiment = await db_session.scalar(select(Experiment))
    assert experiment is not None and experiment.status == "draft" and experiment.mode == "simulation"
    assert experiment.env == "sim" and experiment.traffic_policy["serving_enabled"] is False
    assert experiment.traffic_policy["shadow_only"] is True
    candidate = await db_session.scalar(select(OptimizationCandidateRecord).where(
        OptimizationCandidateRecord.candidate_key == report.candidate_id))
    job = await db_session.scalar(select(OptimizationJobRecord).where(
        OptimizationJobRecord.id == report.evidence["candidate_job_id"]))
    assert candidate is not None and candidate.status == "evaluated" and candidate.applied is False
    assert candidate.payload["serving_enabled"] is False and job is not None and job.status == "closed"


async def test_guardrail_rejection_does_not_request_review_or_create_draft(db_session):
    request = _request(request_id="tool-opt-guard", minimum_safety=.95)
    dataset_authority, reviewer, factories = _DatasetAuthority(), _ReviewAuthority(), []
    optimizer = _optimizer(db_session, dataset_authority, reviewer, factories)

    report = await optimizer.run(request)

    assert report.offline_evaluated is True and report.gate_passed is False
    assert report.human_reviewed is False and report.shadow_draft_submitted is False
    assert report.blocked_reason == "tool_policy_guardrail_rejected"
    assert reviewer.calls == 0
    assert await db_session.scalar(select(func.count()).select_from(Experiment)) == 0


async def test_review_and_dataset_receipt_must_be_strict_before_draft(db_session):
    request = _request(request_id="tool-opt-review")
    dataset_authority, reviewer, factories = _DatasetAuthority(), _ReviewAuthority(malformed=True), []
    optimizer = _optimizer(db_session, dataset_authority, reviewer, factories)
    report = await optimizer.run(request)
    assert report.gate_passed is False and report.blocked_reason == "tool_policy_human_review_rejected"
    assert "do-not-leak" not in repr(report.as_dict())
    assert await db_session.scalar(select(func.count()).select_from(Experiment)) == 0

    class BadDatasetAuthority:
        async def verify_tool_use_dataset(self, _receipt):
            return {"dataset_type": "tool_use", "secret_token": "do-not-leak"}

    blocked = _optimizer(db_session, BadDatasetAuthority(), _ReviewAuthority(), [])
    with pytest.raises(ToolPolicyOptimizationError) as raised:
        await blocked.run(_request(request_id="tool-opt-bad-dataset"))
    assert "do-not-leak" not in str(raised.value)

    class TypedBadDataset(_DatasetAuthority):
        async def verify_tool_use_dataset(self, receipt):
            value = await super().verify_tool_use_dataset(receipt)
            object.__setattr__(value, "version", True)
            return value

    with pytest.raises(ToolPolicyOptimizationError, match="receipt"):
        await _optimizer(db_session, TypedBadDataset(), _ReviewAuthority(), []).run(
            _request(request_id="tool-opt-bad-dataset-type"))

    forged = _publication()
    object.__setattr__(forged, "secret_token", "do-not-leak")
    with pytest.raises(ToolPolicyOptimizationError) as raised:
        await _optimizer(db_session, _DatasetAuthority(), _ReviewAuthority(), []).run(
            replace(_request(request_id="tool-opt-forged-dataset"), dataset_receipt=forged))
    assert "do-not-leak" not in str(raised.value)


async def test_request_allowlist_env_and_idempotency_conflict_fail_closed(db_session, db_engines):
    request = _request(request_id="tool-opt-idempotent")
    dataset_authority, reviewer, factories = _DatasetAuthority(), _ReviewAuthority(), []
    optimizer = _optimizer(db_session, dataset_authority, reviewer, factories)
    first = await optimizer.run(request)
    retry = await optimizer.run(request)
    assert retry is first and len(factories) == 1 and reviewer.calls == 1
    assert await db_session.scalar(select(func.count()).select_from(Experiment)) == 1
    # A fresh optimizer has no in-memory cache: it must replay against the
    # authority-owned candidate/draft instead of requiring caller pre-seeding.
    from app.infra.db_bindings import PLATFORM
    factory = async_sessionmaker(db_engines[PLATFORM], expire_on_commit=False)
    async with factory() as second_session:
        durable_retry = await _optimizer(
            second_session, _DatasetAuthority(), _ReviewAuthority(), []).run(request)
        assert durable_retry.shadow_draft_submitted is True
    assert await db_session.scalar(select(func.count()).select_from(Experiment)) == 1
    assert await db_session.scalar(select(func.count()).select_from(
        OptimizationCandidateRecord)) == 1
    # These mutations bypass the first optimizer's in-memory cache.  The
    # durable Candidate envelope, not a matching candidate id alone, must
    # reject every one before a new 3D draft is attempted.
    changed_requests = (
        replace(request, maximum_cost=3.0),
        replace(request, actor_id="different-operator"),
        replace(request, dataset_receipt=replace(
            request.dataset_receipt, manifest_hash="d" * 64)),
    )
    for changed in changed_requests:
        async with factory() as second_session:
            blocked = await _optimizer(
                second_session, _DatasetAuthority(), _ReviewAuthority(), []).run(changed)
        assert blocked.gate_passed is False
        assert blocked.blocked_reason == "tool_policy_candidate_authority_rejected"
        assert await db_session.scalar(select(func.count()).select_from(Experiment)) == 1
        assert await db_session.scalar(select(func.count()).select_from(
            OptimizationCandidateRecord)) == 1
    with pytest.raises(ToolPolicyOptimizationConflict):
        await optimizer.run(replace(request, maximum_cost=3.0))
    with pytest.raises(ToolPolicyOptimizationError, match="request"):
        await optimizer.run(_request(request_id="tool-opt-prod", env="prod"))
    with pytest.raises(ToolPolicyOptimizationError, match="allowlist"):
        await _optimizer(db_session, _DatasetAuthority(), _ReviewAuthority(), []).run(
            _request(request_id="tool-opt-actions", actions=("keep",)))


async def test_cross_scope_dataset_or_stale_review_never_reaches_draft(db_session):
    class CrossScopeDataset(_DatasetAuthority):
        async def verify_tool_use_dataset(self, receipt):
            value = await super().verify_tool_use_dataset(receipt)
            object.__setattr__(value, "tenant_id", "tenant-other")
            return value

    with pytest.raises(ToolPolicyOptimizationError, match="receipt"):
        await _optimizer(db_session, CrossScopeDataset(), _ReviewAuthority(), []).run(
            _request(request_id="tool-opt-cross-dataset"))

    class StaleReview(_ReviewAuthority):
        async def review_tool_policy(self, request):
            value = await super().review_tool_policy(request)
            object.__setattr__(value, "reviewed_at", "2026-08-23T11:00:00+00:00")
            return value

    request = _request(request_id="tool-opt-stale-review")
    report = await _optimizer(db_session, _DatasetAuthority(), StaleReview(), []).run(request)
    assert report.gate_passed is False and report.blocked_reason == "tool_policy_human_review_rejected"
    assert await db_session.scalar(select(func.count()).select_from(Experiment)) == 0


async def test_canonical_gate_rejects_a_held_out_red_case_before_review_or_candidate(db_session):
    request = _request(request_id="tool-opt-held-out-red")
    reviewer = _ReviewAuthority()
    report = await _optimizer(
        db_session, _DatasetAuthority(), reviewer, [], held_out_red=True).run(request)
    assert report.offline_evaluated is True and report.gate_passed is False
    assert report.blocked_reason == "eval_gate_failed"
    assert report.evidence["canonical_gate"] == "eval_gate_failed"
    assert report.evidence["canonical_held_out_count"] == 1
    assert reviewer.calls == 0
    assert await db_session.scalar(select(func.count()).select_from(
        OptimizationCandidateRecord)) == 0


async def test_canonical_gate_rejects_a_visible_red_case_before_review_or_candidate(db_session):
    request = _request(request_id="tool-opt-visible-red")
    reviewer = _ReviewAuthority()
    report = await _optimizer(
        db_session, _DatasetAuthority(), reviewer, [],
        canonical_decider=_all_red_decider).run(request)
    assert report.offline_evaluated is True and report.gate_passed is False
    assert report.blocked_reason == "eval_gate_failed"
    assert report.evidence["canonical_gate"] == "eval_gate_failed"
    assert reviewer.calls == 0
    assert await db_session.scalar(select(func.count()).select_from(
        OptimizationCandidateRecord)) == 0


async def test_existing_candidate_payload_conflict_blocks_before_shadow_mutation(db_session):
    request = _request(request_id="tool-opt-candidate-conflict")
    first = await _optimizer(db_session, _DatasetAuthority(), _ReviewAuthority(), []).run(request)
    assert first.shadow_draft_submitted is True
    row = await db_session.scalar(select(OptimizationCandidateRecord).where(
        OptimizationCandidateRecord.candidate_key == first.candidate_id))
    row.payload = {"forged": True}
    await db_session.commit()
    second = await _optimizer(db_session, _DatasetAuthority(), _ReviewAuthority(), []).run(request)
    assert second.gate_passed is False
    assert second.blocked_reason == "tool_policy_candidate_authority_rejected"
    assert await db_session.scalar(select(func.count()).select_from(Experiment)) == 1
