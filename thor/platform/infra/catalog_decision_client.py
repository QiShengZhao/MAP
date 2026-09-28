"""DTO-only client for Catalog-owned AgentDecision context."""
from __future__ import annotations

from fastapi import HTTPException

from thor.platform.infra.service_client import CommerceConnectorClient


class CatalogDecisionClient(CommerceConnectorClient):
    url_setting = "CATALOG_SERVICE_URL"

    async def context_for_run(self, *, tenant_id: str, run_id: str) -> dict:
        # The platform archive process may not silently fall back to a Catalog
        # session.  A missing service endpoint is an unavailable optional
        # enrichment, handled by its caller.
        if not self.remote:
            raise HTTPException(503, "Catalog decision RPC unavailable")
        return await self._call(
            "GET", "/internal/catalog/decision-context",
            params={"tenant_id": tenant_id, "run_id": run_id})


catalog_decision_client = CatalogDecisionClient()
