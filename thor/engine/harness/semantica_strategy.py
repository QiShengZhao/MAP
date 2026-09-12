"""SemanticaContextStrategy — semantic retrieval via governed MCP.

Replaces the lexical-only ``memory_items`` in :class:`ContextMaterial` with
decision precedents retrieved from Semantica's knowledge graph through the
existing ``McpClient`` → HTTP bridge → stdio MCP path.

Design constraints that shape this class:

* ``ContextStrategy.assemble`` is **synchronous** (the Protocol and every
  existing caller assume it).  MCP calls are **async** (httpx).  The bridge
  between them is a duck-typed ``prefetch`` method that the Runner calls
  *before* ``assemble`` — the Protocol is untouched, ``DefaultContextStrategy``
  is untouched, and the sync/async boundary stays where it belongs.
* Degradation is explicit: if ``prefetch`` fails or returns nothing, the
  strategy falls back to the caller's pre-fetched lexical ``memory_items``.
  No silent failure — the warning is logged.
* The bin-packing / token-budget / system-prompt assembly logic is inherited
  from ``DefaultContextStrategy`` unchanged; only the *data source* swaps.
"""
from __future__ import annotations

import json
import logging
from dataclasses import replace
from typing import TYPE_CHECKING

from thor.engine.harness.context import (
    ContextBudget,
    ContextMaterial,
    DefaultContextStrategy,
    MemoryItem,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger("engine.semantica_strategy")

_MCP_TOOL = "mcp.semantica.find_precedents"


class SemanticaContextStrategy(DefaultContextStrategy):
    """Augments context with semantic decision precedents from Semantica.

    Constructed with the tenant_id (available at Runner construction time
    in ``worker.py`` and ``workflow.py``).  The Runner calls ``prefetch``
    — if present — before ``assemble``; this class implements ``prefetch``
    to call Semantica's ``find_precedents`` MCP tool, map the returned
    precedents to :class:`MemoryItem`, and store them for ``assemble`` to use.
    """

    def __init__(self, tenant_id: str):
        self._tenant_id = tenant_id
        self._semantic_items: tuple[MemoryItem, ...] = ()

    async def prefetch(self, db: "AsyncSession", query: str,
                       max_results: int = 5) -> None:
        """Call Semantica find_precedents before assemble (async, MCP-over-HTTP).

        Not part of the ``ContextStrategy`` Protocol — the Runner checks
        ``hasattr(self._context_strategy, 'prefetch')`` and calls it if
        present.  ``DefaultContextStrategy`` does not have it, so the default
        path is unaffected.
        """
        if not query.strip():
            self._semantic_items = ()
            return
        try:
            from thor.llm_runtime.mcp_client import call_tool as mcp_call
            raw = await mcp_call(
                db, self._tenant_id, _MCP_TOOL,
                {"scenario": query, "max_results": max_results},
            )
            data = json.loads(raw) if isinstance(raw, str) else raw
            precedents = data.get("precedents") or []
            self._semantic_items = tuple(
                _precedent_to_memory(p, i)
                for i, p in enumerate(precedents)
                if isinstance(p, dict) and isinstance(p.get("decision"), dict)
            )
            if self._semantic_items:
                log.info("semantica prefetch: %d precedents for query %.60s",
                         len(self._semantic_items), query)
        except Exception as exc:  # noqa: BLE001
            log.warning("Semantica retrieval failed, falling back to lexical: %s",
                        exc)
            self._semantic_items = ()

    def assemble(self, material: ContextMaterial,
                 budget: ContextBudget):
        """Use semantic items if prefetch populated them; else lexical fallback."""
        if self._semantic_items:
            material = replace(material, memory_items=self._semantic_items)
        return super().assemble(material, budget)


def _precedent_to_memory(precedent: dict, recency_rank: int) -> MemoryItem:
    """Map a Semantica precedent record to a MemoryItem for the bin-packer."""
    decision = precedent.get("decision") or {}
    scenario = decision.get("scenario", "")
    reasoning = decision.get("reasoning", "")
    outcome = decision.get("outcome", "")
    category = decision.get("category", "")
    decision_id = decision.get("id", "")
    similarity = float(precedent.get("similarity", 0.0) or 0.0)
    # Clamp to [0, 1] — MemoryItem.confidence drives sort order, not billing.
    confidence = max(0.0, min(similarity, 1.0))
    content = (
        f"[semantica/precedent:{category}] {scenario}. "
        f"Reasoning: {reasoning}. Outcome: {outcome}."
    )
    return MemoryItem(
        id=f"semantica:{decision_id}",
        content=content,
        confidence=confidence,
        pinned=False,
        recency_rank=recency_rank,
    )
