"""Tests for SemanticaContextStrategy (Phase 3).

These tests verify the strategy's data-source swap (semantic vs lexical),
the duck-typed prefetch mechanism, degradation on MCP failure, and the
config-flag gating at the worker and workflow injection points.
"""
from types import SimpleNamespace

import pytest

from thor.engine.harness.context import (
    ContextBudget,
    ContextMaterial,
    DefaultContextStrategy,
    MemoryItem,
)
from thor.engine.harness.semantica_strategy import (
    SemanticaContextStrategy,
    _precedent_to_memory,
)


# ── _precedent_to_memory ───────────────────────────────────────────────────

def test_precedent_to_memory_maps_all_fields():
    precedent = {
        "decision": {
            "id": "dec-001",
            "category": "refund_policy",
            "scenario": "Refund past 14-day window",
            "reasoning": "Policy excludes opened items",
            "outcome": "denied",
        },
        "similarity": 0.75,
    }
    mi = _precedent_to_memory(precedent, recency_rank=0)
    assert mi.id == "semantica:dec-001"
    assert mi.confidence == 0.75
    assert mi.pinned is False
    assert mi.recency_rank == 0
    assert "refund_policy" in mi.content
    assert "denied" in mi.content


def test_precedent_to_memory_clamps_confidence():
    """Similarity outside [0,1] is clamped, not propagated."""
    precedent = {
        "decision": {"id": "d", "category": "c", "scenario": "s",
                     "reasoning": "r", "outcome": "o"},
        "similarity": 1.5,
    }
    mi = _precedent_to_memory(precedent, recency_rank=0)
    assert mi.confidence == 1.0

    precedent["similarity"] = -0.3
    mi = _precedent_to_memory(precedent, recency_rank=0)
    assert mi.confidence == 0.0


def test_precedent_to_memory_handles_missing_fields():
    """Missing decision fields are tolerated (empty string)."""
    mi = _precedent_to_memory({"decision": {"id": "d"}, "similarity": 0.5},
                              recency_rank=2)
    assert mi.id == "semantica:d"
    assert mi.recency_rank == 2


# ── assemble: fallback and swap ─────────────────────────────────────────────

_MATERIAL = ContextMaterial(
    system_prompt="You are a test agent.",
    user_message="What is the refund policy?",
    memory_items=(
        MemoryItem(id="lex-1", content="lexical memory A", confidence=0.5),
        MemoryItem(id="lex-2", content="lexical memory B", confidence=0.3),
    ),
)
_BUDGET = ContextBudget(max_tokens=1_000_000)


def test_assemble_falls_back_to_lexical_without_prefetch():
    """No prefetch call → strategy uses the caller's memory_items."""
    strat = SemanticaContextStrategy("tenant-1")
    result = strat.assemble(_MATERIAL, _BUDGET)
    content = result.messages[0]["content"]
    assert "lexical memory A" in content
    assert "lexical memory B" in content
    assert "lex-1" in result.included_memory_ids


def test_assemble_uses_semantic_after_prefetch():
    """After prefetch populates semantic_items, they replace lexical."""
    strat = SemanticaContextStrategy("tenant-1")
    strat._semantic_items = (
        MemoryItem(id="semantica:dec-1", content="semantic precedent",
                   confidence=0.9),
    )
    result = strat.assemble(_MATERIAL, _BUDGET)
    content = result.messages[0]["content"]
    assert "semantic precedent" in content
    assert "lexical memory A" not in content
    assert "semantica:dec-1" in result.included_memory_ids
    assert "lex-1" not in result.included_memory_ids


def test_assemble_inherits_bin_packing_from_default():
    """Token budget truncation works the same as DefaultContextStrategy."""
    strat = SemanticaContextStrategy("tenant-1")
    strat._semantic_items = (
        MemoryItem(id="sem-1", content="A" * 1000, confidence=0.9),
        MemoryItem(id="sem-2", content="B" * 1000, confidence=0.8),
    )
    # Tight budget forces truncation.
    result = strat.assemble(_MATERIAL,
                            ContextBudget(max_tokens=50))
    assert result.truncated is True
    assert len(result.dropped_memory_ids) > 0


# ── prefetch: duck-typing and degradation ──────────────────────────────────

def test_default_strategy_has_no_prefetch():
    """DefaultContextStrategy must NOT have prefetch — runner skips it."""
    assert not hasattr(DefaultContextStrategy(), "prefetch")


def test_semantica_strategy_has_prefetch():
    assert hasattr(SemanticaContextStrategy("t"), "prefetch")


async def test_prefetch_handles_empty_query():
    """Empty query → no MCP call, no semantic items."""
    strat = SemanticaContextStrategy("tenant-1")
    await strat.prefetch(None, "")
    assert strat._semantic_items == ()


async def test_prefetch_degrades_on_mcp_failure():
    """MCP call raising → fallback to empty, not exception."""
    strat = SemanticaContextStrategy("tenant-1")
    # A None db will cause the MCP client to fail internally.
    await strat.prefetch(None, "some query")
    assert strat._semantic_items == ()


async def test_prefetch_populates_from_mcp_result(monkeypatch):
    """Successful MCP call → semantic items populated."""

    async def fake_mcp_call(db, tenant_id, full_name, args):
        import json
        return json.dumps({
            "precedents": [
                {"decision": {
                    "id": "dec-abc",
                    "category": "pricing",
                    "scenario": "Price drop request",
                    "reasoning": "Competitor matched",
                    "outcome": "approved",
                }, "similarity": 0.88},
            ]
        })

    monkeypatch.setattr(
        "thor.llm_runtime.mcp_client.call_tool", fake_mcp_call)
    strat = SemanticaContextStrategy("tenant-1")
    await strat.prefetch(SimpleNamespace(), "Price drop request")
    assert len(strat._semantic_items) == 1
    assert strat._semantic_items[0].id == "semantica:dec-abc"
    assert strat._semantic_items[0].confidence == 0.88
