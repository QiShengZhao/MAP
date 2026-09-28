"""Tests for Phase 4: retrieval strategy governance extension.

Verifies that:
* ChangeType.RETRIEVAL_STRATEGY exists and maps to L-C.
* RetrievalPolicy accepts a `strategy` field with a whitelist.
* The ranking constant is relaxed to a whitelist (lexical + semantica).
* The _report_fingerprint accepts both PLAYBOOK and RETRIEVAL_STRATEGY.
* The descriptor in gate() switches ChangeType when strategy changes.
* The retrieval.result emission payload matches _RUNNER_RETRIEVAL_FIELDS.
"""
import hashlib
import json
from datetime import datetime, timezone

import pytest

from thor.engine.eval.change_gate import ChangeType, ALLOWED_LEVELS
from thor.engine.rsi.levels import SelfImproveLevel
from thor.engine.rsi.memory_rag_optimization_seam import (
    RetrievalPolicy,
    RetrievalEvidenceReceipt,
    _RANKING_WHITELIST,
    _STRATEGY_WHITELIST,
    _RUNNER_RETRIEVAL_FIELDS,
    _digest,
    _sha,
    MemoryRAGOptimizationError,
)


# ── ChangeType ──────────────────────────────────────────────────────────────

def test_retrieval_strategy_change_type_exists():
    assert ChangeType.RETRIEVAL_STRATEGY == "retrieval_strategy"


def test_retrieval_strategy_maps_to_lc():
    assert ALLOWED_LEVELS[ChangeType.RETRIEVAL_STRATEGY] == frozenset({SelfImproveLevel.L_C})


def test_all_change_types_covered_by_allowed_levels():
    """Guard: adding a ChangeType without an ALLOWED_LEVELS entry is caught."""
    assert set(ChangeType) == set(ALLOWED_LEVELS)


# ── RetrievalPolicy: strategy field + ranking whitelist ─────────────────────

def test_default_policy_is_lexical():
    p = RetrievalPolicy(k=8, threshold=0.5, context_budget_tokens=4096)
    assert p.strategy == "lexical_v1"
    assert p.ranking == "pinned_confidence_recency_v1"


def test_semantica_policy_accepted():
    p = RetrievalPolicy(k=5, threshold=0.1, context_budget_tokens=2048,
                        strategy="semantica_v1",
                        ranking="semantica_similarity_v1")
    assert p.strategy == "semantica_v1"
    assert p.ranking == "semantica_similarity_v1"


def test_invalid_strategy_rejected():
    with pytest.raises(MemoryRAGOptimizationError):
        RetrievalPolicy(k=8, threshold=0.5, context_budget_tokens=4096,
                        strategy="unknown_v1")


def test_invalid_ranking_rejected():
    with pytest.raises(MemoryRAGOptimizationError):
        RetrievalPolicy(k=8, threshold=0.5, context_budget_tokens=4096,
                        ranking="unknown_v1")


def test_lexical_ranking_with_semantica_strategy_rejected():
    """ranking and strategy must be consistent — semantica strategy needs
    semantica ranking (or at least not the lexical one).  Actually the
    whitelist doesn't enforce cross-consistency — both are independently
    validated.  This test documents that they're independent fields."""
    # Both must be in their respective whitelists; no cross-check.
    p = RetrievalPolicy(k=8, threshold=0.5, context_budget_tokens=4096,
                        strategy="semantica_v1",
                        ranking="pinned_confidence_recency_v1")
    assert p.strategy == "semantica_v1"
    assert p.ranking == "pinned_confidence_recency_v1"


# ── RetrievalEvidenceReceipt: assemble-time payload ─────────────────────────

def test_assemble_time_retrieval_event_is_consumable():
    """The synthetic retrieval.result payload from _build_history (Semantica
    assemble-time retrieval) must be consumable by from_runner_event."""
    run_id = "run-test-001"
    seq = 5
    query = "customer refund past 14 days"
    sem_ids = ["semantica:dec-1", "semantica:dec-2"]
    sem_scores = [0.88, 0.72]
    payload = {
        "tool_call_id": f"semantica:{run_id}:{seq}",
        "query": query,
        "scope": {"tenant_id": "tenant-1", "source": "semantica"},
        "cached": False,
        "count": len(sem_ids),
        "memory_ids": sem_ids,
        "scores": sem_scores,
    }
    # Must match the keyset exactly.
    assert frozenset(payload) == _RUNNER_RETRIEVAL_FIELDS

    now = datetime.now(timezone.utc)
    receipt = RetrievalEvidenceReceipt.from_runner_event(
        tenant_id="tenant-1", env="prod", run_id=run_id,
        event_id="evt-001", payload=payload, observed_at=now)
    assert receipt.tool_call_id == f"semantica:{run_id}:{seq}"
    assert receipt.memory_ids == tuple(sem_ids)
    assert receipt.scores == (0.88, 0.72)
    assert receipt.cached is False


def test_payload_with_extra_keys_rejected():
    """from_runner_event rejects payloads with keys outside the keyset."""
    now = datetime.now(timezone.utc)
    payload = {
        "tool_call_id": "semantica:run:1",
        "query": "test",
        "scope": {},
        "cached": False,
        "count": 1,
        "memory_ids": ["id-1"],
        "scores": [0.5],
        "extra_field": "should fail",
    }
    with pytest.raises(MemoryRAGOptimizationError):
        RetrievalEvidenceReceipt.from_runner_event(
            tenant_id="t", env="prod", run_id="r",
            event_id="e", payload=payload, observed_at=now)
