"""Analytics Data API reader for 3C3 repeated tool-call facts.

The optimizer must not open a second Doris connection or accept caller SQL.
This adapter therefore delegates to the registry-backed Data API metric
``rsi_fact_tool_calls``.  The metric is seeded with the other core metrics and
contains the fixed ``event_type='tool.call'`` predicate.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from thor.data.analytics.data_api import DataAPI, TenantContextRequired
from thor.engine.rsi.code_optimizer import ToolCallFact


class AnalyticsFactToolCallSource:
    """Production ``FactToolCallSource`` backed by Doris via Data API."""

    def __init__(self, *, data_api: DataAPI | None = None,
                 metric: str = "rsi_fact_tool_calls") -> None:
        self.data_api = data_api or DataAPI()
        self.metric = metric

    async def fetch(self, *, tenant_id: str, env: str,
                    since: datetime | None = None,
                    limit: int = 10_000) -> tuple[ToolCallFact, ...]:
        if not tenant_id or env not in ("prod", "sim"):
            raise TenantContextRequired(
                "fact_tool_calls reads require an explicit tenant_id and env")
        rows = await self.data_api.query_async(
            self.metric, tenant_id=tenant_id, env=env, since=since,
            limit=limit, dimensions={"source": "rsi"})
        if not isinstance(rows, (list, tuple)):
            raise TypeError(
                "rsi_fact_tool_calls Data API metric must return rows")
        facts: list[ToolCallFact] = []
        for row in rows:
            if not isinstance(row, dict):
                raise TypeError("fact_tool_calls metric returned a non-row value")
            # Data API owns tenant/env predicates; do not trust row values to
            # override the request context.  Still validate the key fields so
            # malformed ingestion is visible to the optimizer.
            facts.append(ToolCallFact(
                tenant_id=tenant_id, run_id=str(row.get("run_id") or ""),
                seq=int(row.get("seq")),
                tool_name=str(row.get("tool_name") or "")))
        return tuple(sorted(facts, key=lambda item: (item.run_id, item.seq)))
