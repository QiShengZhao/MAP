"""3C5 local-only Memory/RAG seam: offline objective plus canonical gate."""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from agent.engine.contracts import EvalCase, EvalSuite, Expr, Snapshot
from agent.engine.eval import scoring
from agent.engine.eval.held_out import is_held_out
from agent.engine.eval.runner import DecisionRecord
from agent.engine.harness.context import ContextMaterial, MemoryItem
from agent.engine.rsi.context_optimizer import ContextReplay
from agent.engine.rsi.memory_rag_optimization_seam import (
    ContextReplayEvidence, EvidenceVerificationReceipt, HumanReviewReceipt,
    MemoryRAGGateReceipt, MemoryRAGOptimizationError, MemoryRAGOptimizationRequest,
    MemoryRAGOptimizationService, RetrievalEvidenceReceipt, RetrievalPolicy,
    RetrievalReplayLabel,
)
from agent.execution.runner import Runner


NOW = datetime(2026, 8, 24, 12, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _clean_scoring_registry():
    scoring.clear()
    scoring.register("memory-rag-gate", lambda _case, _decision: {
        "self_consistency": 1.0, "action_efficiency": 1.0})
    yield
    scoring.clear()


class _EvidenceAuthority:
    async def verify(self, *, tenant_id, env, evidence_fingerprint):
        return EvidenceVerificationReceipt(
            tenant_id=tenant_id, env=env, evidence_fingerprint=evidence_fingerprint,
            authority="offline-retrieval-eval", authority_version="v1",
            verified=True, verified_at=NOW)


def _snapshot(marker: str = "visible") -> Snapshot:
    return Snapshot(signals={"marker": marker}, memory_hits=(), objective_id="rag-objective",
                    available_tools=("commerce.pricing.set",), playbook_id="rag.selection",
                    playbook_version=1, clock="2026-08-24T12:00:00Z")


def _case(case_id: str, marker: str = "visible") -> EvalCase:
    return EvalCase(id=case_id, domain="memory-rag", input_snapshot=_snapshot(marker),
                    assertions=(Expr.compile("price_cents >= cost_cents * 1.1"),),
                    scoring="memory-rag-gate", n_repeats=1)


def _suite(*, held_out_case: bool = False) -> EvalSuite:
    if not held_out_case:
        return EvalSuite(id="memory-rag.canonical", cases=(_case("rag.gate.green"),),
                         baseline_score=.5, gate_threshold=1.0, held_out_ratio=.2)
    ratio = .5
    visible_id = next(f"rag.visible.{i}" for i in range(1000)
                      if not is_held_out(f"rag.visible.{i}", ratio))
    held_out_id = next(f"rag.held-out.{i}" for i in range(1000)
                       if is_held_out(f"rag.held-out.{i}", ratio))
    return EvalSuite(id="memory-rag.held-out", cases=(
        _case(visible_id, "visible"), _case(held_out_id, "held-out")),
        baseline_score=.5, gate_threshold=1.0, held_out_ratio=ratio)


async def _good_decider(_snapshot):
    return DecisionRecord(action="commerce.pricing.set",
                          variables={"price_cents": 1200, "cost_cents": 1000}, cost_tokens=10)


async def _bad_decider(_snapshot):
    return DecisionRecord(action="commerce.pricing.set",
                          variables={"price_cents": 900, "cost_cents": 1000}, cost_tokens=10)


async def _held_out_red_decider(snapshot):
    return await (_bad_decider(snapshot) if snapshot.signals["marker"] == "held-out"
                  else _good_decider(snapshot))


def _service(*, decider=_good_decider, suite=None, **kwargs):
    return MemoryRAGOptimizationService(evidence_authority=_EvidenceAuthority(),
                                        suite=suite or _suite(), decider=decider,
                                        clock=lambda: NOW, **kwargs)


async def _runner_evidence() -> RetrievalEvidenceReceipt:
    """Use Runner's current retrieval.result emitter, not a hand-shaped signal."""
    runner = Runner("tenant-rag", "run-rag", "workspace-rag")
    emitted: list[tuple[str, dict]] = []

    async def emit(_db, event_type, payload):
        emitted.append((event_type, payload))

    runner.emit = emit
    await runner._emit_retrieval_result(
        None, SimpleNamespace(id="tool-rag", args={"query": "pricing history", "scope": "workspace"}),
        json.dumps([{"id": "mem-a", "confidence": .95}, {"id": "mem-b", "confidence": .4}]),
        cached=False)
    event_type, payload = emitted[0]
    assert event_type == "retrieval.result"
    return RetrievalEvidenceReceipt.from_runner_event(
        tenant_id="tenant-rag", env="sim", run_id="run-rag", event_id="event-rag-1",
        payload=payload, observed_at=NOW)


async def _request(request_id: str = "rag-request-1") -> MemoryRAGOptimizationRequest:
    evidence = await _runner_evidence()
    return MemoryRAGOptimizationRequest(
        request_id=request_id, tenant_id="tenant-rag", env="sim",
        baseline=RetrievalPolicy(k=2, threshold=.2, context_budget_tokens=256),
        ks=(1, 2), thresholds=(.2, .8), context_budgets=(128, 256),
        retrieval_evidence=(evidence,), replay_labels=(RetrievalReplayLabel(
            evidence_id=evidence.event_id, tenant_id="tenant-rag", env="sim", run_id="run-rag",
            relevant_ids=frozenset({"mem-a"}), reward=0.0, label_authority="offline-eval-v1",
            labeled_at=NOW),), context_evidence=(ContextReplayEvidence(
            evidence_id="context-rag-1", tenant_id="tenant-rag", env="sim", replay=ContextReplay(
                ContextMaterial(system_prompt="rag system", memory_items=(
                    MemoryItem("mem-a", "important memory" * 8, confidence=.95),
                    MemoryItem("mem-b", "secondary memory" * 8, confidence=.4))),
                expected_memory_ids=("mem-a",), reward=0.0),
            authority="offline-context-eval-v1", observed_at=NOW),))


def _review(draft, *, approval_ref="review-rag-1", reviewed_at=NOW, approved=True):
    return HumanReviewReceipt(approval_ref=approval_ref, reviewer_id="reviewer-rag",
                              role="memory_rag_reviewer", tenant_id=draft.tenant_id, env=draft.env,
                              candidate_fingerprint=draft.candidate_fingerprint, approved=approved,
                              reviewed_at=reviewed_at)


@pytest.mark.asyncio
async def test_runner_signal_candidate_canonical_gate_human_shadow_and_rollback():
    request = await _request()
    service = _service()
    draft = await service.propose(request)
    assert draft.mode == "draft" and draft.candidate == RetrievalPolicy(1, .2, 128)
    assert await service.propose(request) is draft
    review = _review(draft)
    gate = await service.gate(gate_id="rag-gate-1", draft=draft, review=review)
    assert gate.approved is True and gate.canonical_reason == "approved"
    assert gate.held_out_included is True and gate.eval_suite_id == "memory-rag.canonical"
    shadow = await service.approve(gate=gate, review=review)
    assert shadow.mode == "shadow" and shadow.applied_to_runner is False
    rollback = await service.rollback(rollback_id="rag-rollback-1", shadow=shadow)
    assert rollback.mode == "draft" and rollback.restored_policy == request.baseline


@pytest.mark.asyncio
async def test_forged_gate_receipt_cannot_bypass_service_owned_canonical_report():
    service = _service()
    draft = await service.propose(await _request())
    review = _review(draft)
    forged = MemoryRAGGateReceipt(
        gate_id="forged", tenant_id=draft.tenant_id, env=draft.env,
        candidate_fingerprint=draft.candidate_fingerprint, approved=True,
        canonical_reason="approved", canonical_report_fingerprint="0" * 64,
        eval_suite_id="memory-rag.canonical", held_out_included=True, issued_at=NOW)
    with pytest.raises(MemoryRAGOptimizationError, match="canonical gate is invalid"):
        await service.approve(gate=forged, review=review)


@pytest.mark.asyncio
async def test_canonical_gate_red_or_held_out_red_never_creates_shadow():
    request = await _request()
    red_service = _service(decider=_bad_decider)
    red_draft = await red_service.propose(request)
    red_review = _review(red_draft)
    red_gate = await red_service.gate(gate_id="rag-gate-red", draft=red_draft, review=red_review)
    assert red_gate.approved is False and red_gate.canonical_reason == "eval_gate_failed"
    with pytest.raises(MemoryRAGOptimizationError, match="review is not approved"):
        await red_service.approve(gate=red_gate, review=red_review)

    held_service = _service(decider=_held_out_red_decider, suite=_suite(held_out_case=True))
    held_draft = await held_service.propose(await _request("rag-request-held"))
    held_review = _review(held_draft, approval_ref="review-held")
    held_gate = await held_service.gate(gate_id="rag-gate-held", draft=held_draft, review=held_review)
    record = held_service._gates[held_gate.gate_id]
    assert held_gate.approved is False and record.report.eval_report is not None
    assert any(row.held_out and not row.passed for row in record.report.eval_report.results)
    with pytest.raises(MemoryRAGOptimizationError, match="review is not approved"):
        await held_service.approve(gate=held_gate, review=held_review)
    assert not held_service._reviews


@pytest.mark.asyncio
async def test_stale_or_future_review_rejected_before_canonical_gate():
    calls = {"n": 0}

    async def counting_decider(snapshot):
        calls["n"] += 1
        return await _good_decider(snapshot)

    service = _service(decider=counting_decider, max_review_age_seconds=60, max_future_skew_seconds=5)
    draft = await service.propose(await _request())
    for when in (NOW - timedelta(seconds=61), NOW + timedelta(seconds=6)):
        with pytest.raises(MemoryRAGOptimizationError, match="review is expired"):
            await service.gate(gate_id=f"rag-gate-{when.second}", draft=draft,
                               review=_review(draft, approval_ref=f"review-{when.second}", reviewed_at=when))
    assert calls["n"] == 0


@pytest.mark.asyncio
async def test_cross_candidate_review_and_external_service_gate_fail_closed():
    service = _service()
    draft_a = await service.propose(await _request("rag-request-a"))
    draft_b = await service.propose(await _request("rag-request-b"))
    review_a = _review(draft_a, approval_ref="review-a")
    with pytest.raises(MemoryRAGOptimizationError, match="review scope is invalid"):
        await service.gate(gate_id="rag-gate-b", draft=draft_b, review=review_a)
    gate_a = await service.gate(gate_id="rag-gate-a", draft=draft_a, review=review_a)
    other = _service()
    with pytest.raises(MemoryRAGOptimizationError, match="canonical gate is invalid"):
        await other.approve(gate=gate_a, review=review_a)


@pytest.mark.asyncio
async def test_missing_cross_scope_or_forged_evidence_fails_before_draft():
    request = await _request()
    service = _service()
    with pytest.raises(MemoryRAGOptimizationError, match="evidence is required"):
        await service.propose(replace(request, retrieval_evidence=()))
    with pytest.raises(MemoryRAGOptimizationError, match="scope is invalid"):
        await service.propose(replace(request, replay_labels=(replace(request.replay_labels[0], env="prod"),)))
    forged = replace(request.retrieval_evidence[0])
    object.__setattr__(forged, "scores", (.95, .80))
    with pytest.raises(MemoryRAGOptimizationError, match="evidence is invalid"):
        await service.propose(replace(request, retrieval_evidence=(forged,)))


@pytest.mark.asyncio
async def test_request_mutation_gate_collision_and_forged_evidence_fail_closed():
    request = await _request()
    service = _service()
    draft = await service.propose(request)
    with pytest.raises(MemoryRAGOptimizationError, match="request conflicts"):
        await service.propose(replace(request, context_budgets=(256,)))
    review = _review(draft)
    await service.gate(gate_id="rag-gate-3", draft=draft, review=review)
    other = await service.propose(await _request("rag-request-2"))
    with pytest.raises(MemoryRAGOptimizationError, match="gate conflicts"):
        await service.gate(gate_id="rag-gate-3", draft=other, review=_review(other, approval_ref="review-other"))

    class _ForgedAuthority:
        async def verify(self, **_kwargs):
            return object()

    missing = MemoryRAGOptimizationService(evidence_authority=_ForgedAuthority(), suite=_suite(),
                                           decider=_good_decider, clock=lambda: NOW)
    with pytest.raises(MemoryRAGOptimizationError, match="evidence authority rejected"):
        await missing.propose(await _request("rag-request-forged"))
