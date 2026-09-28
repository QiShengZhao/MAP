"""Commerce DTO client for Thor-owned metric execution and shaping."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Mapping

import httpx
from fastapi import HTTPException

from MAPstore.runtime.service_client import CommerceServiceClient


class CommerceAnalyticsClient(CommerceServiceClient):
    url_setting = "THOR_PLATFORM_SERVICE_URL"
    request_timeout = httpx.Timeout(30.0, connect=2.0)

    async def query(self, metric: str, *, tenant_id: str, env: str,
                    since: datetime | None = None,
                    status_in: tuple[str, ...] | None = None,
                    limit: int = 1000,
                    dimensions: Mapping[str, Any] | None = None,
                    shape: bool = False) -> Any:
        if not self.remote:
            raise HTTPException(503, "Thor analytics service URL unavailable")
        data = await self._call("POST", "/internal/platform/analytics/query", json={
            "metric": metric, "tenant_id": tenant_id, "env": env,
            "since": since, "status_in": status_in, "limit": limit,
            "dimensions": list((dimensions or {}).get("dimensions") or ()),
            "shape": shape,
        })
        if not isinstance(data, dict) or "result" not in data:
            raise HTTPException(502, "Thor returned an invalid analytics DTO")
        return data["result"]

    query_async = query


analytics_client = CommerceAnalyticsClient()
