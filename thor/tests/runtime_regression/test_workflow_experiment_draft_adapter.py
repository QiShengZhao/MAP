"""3C2-3 -> 3D draft bridge: proposal evidence and review are never apply."""
from __future__ import annotations

import ast
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from thor.domain.intelligence_models import Experiment, Variant
from thor.domain.optimization_models import (OptimizationCandidateRecord,
                                            OptimizationJobRecord)
from thor.engine.contracts import ContractError, EvalCase, EvalSuite, Expr, Snapshot
from thor.engine.eval import scoring as scoring_registry
from thor.engine.eval.runner import DecisionRecord
from thor.engine.harness.evidence import CriticObjection
from thor.engine.loop.critic import CriticVerdict
from thor.engine.rsi.structure_optimizer import FailureClusterEvidence
from thor.engine.rsi.workflow_experiment_adapter import (
    WorkflowDraftEvidenceReceipt,
    WorkflowExperimentDraftAdapter,
    WorkflowExperimentDraftReceipt,
    WorkflowExperimentDraftRequest,
    WorkflowExperimentDraftSubmissionError,
    WorkflowGateReceipt,
    WorkflowHumanReviewReceipt,
    WorkflowOptimizationDraftService,
)
from thor.engine.rsi.workflow_path import (
    WorkflowProposal,
    WorkflowStructure,
    WorkflowStructureChange,
)


def _proposal() -> WorkflowProposal:
    old = WorkflowStructure(
        workflow_id="workflow-1", version=3,
        node_signature=("agent:collect", "tool:score"),
        edge_signature=(("agent:collect", "tool:score"),))
    new = WorkflowStructure(
        workflow_id="workflow-1", version=4,
        node_signature=("agent:collect", "tool:score", "agent:review"),
        edge_signature=(("agent:collect", "tool:score"),
                        ("tool:score", "agent:review")))
    return WorkflowProposal(
        change=WorkflowStructureChange(old_structure=old, new_structure=new),
        failure_clusters=(FailureClusterEvidence(
            cluster_signature="workflow-timeout", count=5,
            failure_class="timeout", summary="scoring timed out"),),
        outcome_stats=(), critic=CriticVerdict(
            objection=CriticObjection(reason="added review step may add latency",
                                      confidence=0.8)))


def _request(**changes) -> WorkflowExperimentDraftRequest:
    value = dict(
        proposal=_proposal(), tenant_id="tenant-a", env="sim",
        workflow_id="workflow-1", workflow_version=4,
        candidate_id="candidate-wf-4", evaluation_id="eval-run-8",
        idempotency_key="workflow-draft-1", lineage_id="lineage-wf-4")
    value.update(changes)
    return WorkflowExperimentDraftRequest(**value)


def _evidence(request: WorkflowExperimentDraftRequest) -> WorkflowDraftEvidenceReceipt:
    return WorkflowDraftEvidenceReceipt(
        evidence_id="eval-evidence-8",
        evidence_digest="sha256:" + "a" * 64,
        replay_ref="eval-registry://runs/eval-run-8",
        tenant_id=request.tenant_id, env=request.env,
        workflow_id=request.workflow_id, workflow_version=request.workflow_version,
        candidate_id=request.candidate_id, evaluation_id=request.evaluation_id,
        lineage_id=request.lineage_id, proposal_id=request.proposal.proposal_id,
        proposal_fingerprint=request.proposal_fingerprint)


def _gate(request: WorkflowExperimentDraftRequest,
          evidence: WorkflowDraftEvidenceReceipt) -> WorkflowGateReceipt:
    return WorkflowGateReceipt(
        gate_receipt_id="workflow-gate-8", approved=True,
        tenant_id=request.tenant_id, env=request.env,
        workflow_id=request.workflow_id, workflow_version=request.workflow_version,
        candidate_id=request.candidate_id, evaluation_id=request.evaluation_id,
        evidence_id=evidence.evidence_id, idempotency_key=request.idempotency_key,
        lineage_id=request.lineage_id, proposal_id=request.proposal.proposal_id,
        proposal_fingerprint=request.proposal_fingerprint)


def _review(request: WorkflowExperimentDraftRequest,
            evidence: WorkflowDraftEvidenceReceipt) -> WorkflowHumanReviewReceipt:
    return WorkflowHumanReviewReceipt(
        review_receipt_id="workflow-review-8", approved=True,
        confirmed_by="operator-7", confirmed_at="2026-08-24T12:00:00+00:00",
        actor_role="platform_admin", tenant_id=request.tenant_id, env=request.env,
        workflow_id=request.workflow_id, workflow_version=request.workflow_version,
        candidate_id=request.candidate_id, evaluation_id=request.evaluation_id,
        evidence_id=evidence.evidence_id, idempotency_key=request.idempotency_key,
        lineage_id=request.lineage_id, proposal_id=request.proposal.proposal_id,
        proposal_fingerprint=request.proposal_fingerprint)


class _DraftAuthority:
    def __init__(self):
        self.calls = []

    async def create_workflow_draft(self, request, evidence, gate, review):
        self.calls.append((request, evidence, gate, review))
        return WorkflowExperimentDraftReceipt(
            experiment_id="experiment-wf-8", status="draft",
            request_fingerprint=WorkflowExperimentDraftAdapter.fingerprint(
                request, evidence, gate, review),
            tenant_id=request.tenant_id, env=request.env,
            workflow_id=request.workflow_id, workflow_version=request.workflow_version,
            candidate_id=request.candidate_id, evaluation_id=request.evaluation_id,
            proposal_id=request.proposal.proposal_id,
            proposal_fingerprint=request.proposal_fingerprint,
            evidence_id=evidence.evidence_id, gate_receipt_id=gate.gate_receipt_id,
            review_receipt_id=review.review_receipt_id,
            idempotency_key=request.idempotency_key, lineage_id=request.lineage_id)


def _adapter(authority):
    return WorkflowExperimentDraftAdapter(
        authority, clock=lambda: datetime(2026, 8, 24, 12, 5, tzinfo=timezone.utc))


def _suite(passing: bool) -> EvalSuite:
    scoring_registry.register(
        "workflow.draft.scoring", lambda _case, _decision: {
            "self_consistency": 1.0, "action_efficiency": 1.0})
    assertion = "value <= 1" if passing else "value >= 999"
    return EvalSuite(
        id="workflow.draft.suite", baseline_score=0.5, held_out_ratio=0.999999,
        cases=(EvalCase(
            id="workflow.draft.held-out", domain="workflow",
            input_snapshot=Snapshot(
                signals={}, memory_hits=(), objective_id="workflow.objective",
                available_tools=("workflow.draft",), playbook_id="workflow-1",
                playbook_version=4, clock="2026-08-24"),
            assertions=(Expr.compile(assertion),), scoring="workflow.draft.scoring",
            n_repeats=1),))


async def _decider(_snapshot):
    return DecisionRecord(action="workflow.draft", variables={"value": 0})


def _service(session, *, passing=True, evaluation_authority="eval-registry",
             evaluation_authority_version="v1"):
    return WorkflowOptimizationDraftService(
        session, suite=_suite(passing), decider=_decider,
        evaluation_authority=evaluation_authority,
        evaluation_authority_version=evaluation_authority_version,
        clock=lambda: datetime(2026, 8, 24, 12, 5, tzinfo=timezone.utc))


@pytest.mark.asyncio
async def test_bound_evidence_gate_and_human_review_only_create_a_draft():
    authority = _DraftAuthority()
    adapter = _adapter(authority)
    request = _request()
    evidence = _evidence(request)
    receipt = await adapter.submit(request, evidence=evidence,
                                   gate=_gate(request, evidence),
                                   review=_review(request, evidence))

    assert receipt.status == "draft"
    assert receipt.experiment_id == "experiment-wf-8"
    assert len(authority.calls) == 1
    # Same request may replay the same one-time gate receipt; no execution API
    # exists in this adapter, and the 3D authority still owns persistence replay.
    replay = await adapter.submit(request, evidence=evidence,
                                  gate=_gate(request, evidence),
                                  review=_review(request, evidence))
    assert replay == receipt
    assert len(authority.calls) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ("evidence_scope", "gate_scope", "review_scope",
                                    "missing", "extra", "unapproved"))
async def test_invalid_receipts_fail_before_draft_authority_is_called(kind):
    authority = _DraftAuthority()
    adapter = _adapter(authority)
    request = _request()
    evidence = _evidence(request)
    gate = _gate(request, evidence)
    review = _review(request, evidence)
    if kind == "evidence_scope":
        evidence = replace(evidence, tenant_id="other-tenant")
    elif kind == "gate_scope":
        gate = replace(gate, candidate_id="other-candidate")
    elif kind == "review_scope":
        review = replace(review, lineage_id="other-lineage")
    elif kind == "missing":
        gate = None
    elif kind == "extra":
        review = {**asdict(review), "secret_token": "never-leak"}
    else:
        gate = replace(gate, approved=False)

    with pytest.raises(WorkflowExperimentDraftSubmissionError):
        await adapter.submit(request, evidence=evidence, gate=gate, review=review)
    assert authority.calls == []


def test_adapter_has_no_execution_or_apply_import_path():
    """A draft contract must not grow a quiet runner/apply dependency."""
    source = (Path(__file__).resolve().parents[2] / "engine/rsi/workflow_experiment_adapter.py").read_text(
        encoding="utf-8")
    tree = ast.parse(source)
    banned = ("thor.execution", "thor.intelligence.experiment.execution",
              "thor.intelligence.experiment.rollout")
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith(banned), alias.name
        elif isinstance(node, ast.ImportFrom):
            assert not (node.module or "").startswith(banned), node.module


@pytest.mark.asyncio
async def test_gate_receipt_cannot_be_reused_for_a_different_idempotency_slot():
    authority = _DraftAuthority()
    adapter = _adapter(authority)
    request = _request()
    evidence = _evidence(request)
    gate = _gate(request, evidence)
    review = _review(request, evidence)
    await adapter.submit(request, evidence=evidence, gate=gate, review=review)

    conflicting = _request(idempotency_key="workflow-draft-conflict")
    conflict_evidence = _evidence(conflicting)
    # This has a valid shape but is the same approval consumed for other work.
    conflict_gate = _gate(conflicting, conflict_evidence)
    conflict_review = _review(conflicting, conflict_evidence)
    with pytest.raises(WorkflowExperimentDraftSubmissionError, match="gate receipt"):
        await adapter.submit(conflicting, evidence=conflict_evidence,
                             gate=conflict_gate, review=conflict_review)
    assert len(authority.calls) == 1


@pytest.mark.asyncio
async def test_authority_receipt_must_echo_every_binding_and_only_draft_or_submitted():
    class _BadAuthority(_DraftAuthority):
        async def create_workflow_draft(self, request, evidence, gate, review):
            self.calls.append((request, evidence, gate, review))
            return {"experiment_id": "experiment-1", "status": "running"}

    authority = _BadAuthority()
    adapter = _adapter(authority)
    request = _request()
    evidence = _evidence(request)
    with pytest.raises(WorkflowExperimentDraftSubmissionError, match="authority receipt"):
        await adapter.submit(request, evidence=evidence,
                             gate=_gate(request, evidence),
                             review=_review(request, evidence))
    assert len(authority.calls) == 1


def test_request_is_bound_to_the_actual_workflow_proposal_before_any_side_effect():
    with pytest.raises(ContractError, match="proposal"):
        _request(workflow_version=5)


def test_optimization_service_requires_explicit_safe_evaluation_authority(db_session):
    with pytest.raises(WorkflowExperimentDraftSubmissionError, match="unsafe"):
        _service(db_session, evaluation_authority="Bearer secret")
    with pytest.raises(WorkflowExperimentDraftSubmissionError, match="unsafe"):
        _service(db_session, evaluation_authority_version="https://u:p@example/v1")


@pytest.mark.asyncio
async def test_optimization_service_runs_canonical_gate_persists_candidate_then_real_nonserving_draft(db_session):
    request = _request()
    evidence = _evidence(request)
    result = await _service(db_session).submit(request, evidence=evidence,
                                               review=_review(request, evidence))
    assert result.gate_report.approved is True
    assert result.draft_receipt is not None
    assert result.job.status.value == "closed"
    assert result.job.applied_record(request.candidate_id) is None
    receipt = result.draft_receipt
    job = await db_session.get(OptimizationJobRecord, result.job.job_id)
    candidate = await db_session.scalar(select(OptimizationCandidateRecord).where(
        OptimizationCandidateRecord.job_id == result.job.job_id,
        OptimizationCandidateRecord.candidate_key == request.candidate_id))
    row = await db_session.scalar(select(Experiment).where(Experiment.id == receipt.experiment_id))
    variants = list((await db_session.scalars(select(Variant).where(
        Variant.experiment_id == receipt.experiment_id))).all())
    assert job is not None and job.status == "closed"
    assert candidate is not None and candidate.status == "evaluated" and candidate.applied is False
    assert row is not None and row.status == "draft" and row.mode == "simulation"
    assert row.traffic_policy["serving_enabled"] is False
    assert row.traffic_policy["shadow_only"] is True
    assert row.traffic_policy["workflow_draft_submission"]["request"] == request.binding()
    assert {item.key for item in variants} == {"control", "candidate"}
    assert all(item.payload["serving_enabled"] is False and item.payload["shadow_only"] is True
               for item in variants)


@pytest.mark.asyncio
async def test_optimization_service_replays_across_new_session_and_rejects_conflict_before_write(db_session, db_engine):
    request = _request()
    evidence = _evidence(request)
    first = await _service(db_session).submit(request, evidence=evidence,
                                              review=_review(request, evidence))
    assert first.draft_receipt is not None

    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    async with factory() as second_session:
        replay = await _service(second_session).submit(request, evidence=evidence,
                                                       review=_review(request, evidence))
        assert replay.draft_receipt == first.draft_receipt
        conflict = _request(evaluation_id="eval-run-conflict")
        conflict_evidence = _evidence(conflict)
        with pytest.raises(WorkflowExperimentDraftSubmissionError, match="idempotency"):
            await _service(second_session).submit(
                conflict, evidence=conflict_evidence,
                review=_review(conflict, conflict_evidence))
        assert await second_session.scalar(select(func.count()).select_from(Experiment)) == 1


@pytest.mark.asyncio
async def test_optimization_service_canonical_held_out_red_persists_failure_but_creates_no_experiment(db_session):
    request = _request(idempotency_key="workflow-draft-red", candidate_id="candidate-wf-red")
    evidence = _evidence(request)
    result = await _service(db_session, passing=False).submit(
        request, evidence=evidence, review=_review(request, evidence))
    assert result.gate_report.approved is False
    assert result.gate_report.reason == "eval_gate_failed"
    assert result.gate_report.eval_report is not None
    assert result.gate_report.eval_report.held_out_count == 1
    assert result.draft_receipt is None
    candidate = await db_session.scalar(select(OptimizationCandidateRecord).where(
        OptimizationCandidateRecord.job_id == result.job.job_id))
    assert candidate is not None and candidate.status == "failed"
    assert await db_session.scalar(select(func.count()).select_from(Experiment)) == 0


@pytest.mark.asyncio
async def test_red_idempotency_cannot_be_replayed_with_green_suite_or_changed_evaluation_authority(db_session):
    request = _request(idempotency_key="workflow-draft-red-immutable",
                       candidate_id="candidate-wf-red-immutable")
    evidence = _evidence(request)
    first = await _service(db_session, passing=False, evaluation_authority_version="v1").submit(
        request, evidence=evidence, review=_review(request, evidence))
    assert first.draft_receipt is None and first.gate_report.approved is False
    with pytest.raises(WorkflowExperimentDraftSubmissionError, match="idempotency"):
        await _service(db_session, passing=True, evaluation_authority_version="v2").submit(
            request, evidence=evidence, review=_review(request, evidence))
    assert await db_session.scalar(select(func.count()).select_from(Experiment)) == 0


@pytest.mark.asyncio
async def test_idempotency_cannot_change_reward_after_first_persisted_gate(db_session):
    request = _request(idempotency_key="workflow-draft-reward-immutable",
                       candidate_id="candidate-wf-reward-immutable")
    evidence = _evidence(request)
    await _service(db_session, passing=False).submit(
        request, evidence=evidence, review=_review(request, evidence), reward=0.0)
    with pytest.raises(WorkflowExperimentDraftSubmissionError, match="idempotency"):
        await _service(db_session, passing=False).submit(
            request, evidence=evidence, review=_review(request, evidence), reward=1.0)
    candidate = await db_session.scalar(select(OptimizationCandidateRecord).where(
        OptimizationCandidateRecord.candidate_key == request.candidate_id))
    assert candidate is not None and candidate.payload["reward"] == 0.0
    assert await db_session.scalar(select(func.count()).select_from(Experiment)) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("review", (None, {"approved": True, "secret_token": "nope"}))
async def test_optimization_service_missing_or_forged_review_fails_before_any_write(db_session, review):
    request = _request(idempotency_key="workflow-draft-bad-review", candidate_id="candidate-wf-bad")
    evidence = _evidence(request)
    with pytest.raises(WorkflowExperimentDraftSubmissionError):
        await _service(db_session).submit(request, evidence=evidence, review=review)
    assert await db_session.scalar(select(func.count()).select_from(OptimizationJobRecord)) == 0
    assert await db_session.scalar(select(func.count()).select_from(Experiment)) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ("digest", "userinfo", "query", "bearer", "role", "stale", "future"))
async def test_security_shaped_evidence_identity_and_review_are_rejected_before_write(kind):
    authority = _DraftAuthority()
    adapter = _adapter(authority)
    request = _request()
    evidence = _evidence(request)
    gate = _gate(request, evidence)
    review = _review(request, evidence)
    if kind == "digest":
        evidence = replace(evidence, evidence_digest="sha256:not-a-digest")
    elif kind == "userinfo":
        evidence = replace(evidence, replay_ref="https://user:password@example/eval")
    elif kind == "query":
        evidence = replace(evidence, replay_ref="https://example/eval?access_token=secret")
    elif kind == "bearer":
        with pytest.raises(ContractError) as caught:
            _request(candidate_id="Bearer secret")
        assert "secret" not in str(caught.value).lower()
        return
    elif kind == "role":
        review = replace(review, actor_role="operator")
    elif kind == "stale":
        review = replace(review, confirmed_at="2026-08-23T11:00:00+00:00")
    else:
        review = replace(review, confirmed_at="2026-08-24T12:10:01+00:00")
    with pytest.raises((WorkflowExperimentDraftSubmissionError, ContractError)) as caught:
        await adapter.submit(request, evidence=evidence, gate=gate, review=review)
    assert "secret" not in str(caught.value).lower()
    assert authority.calls == []
