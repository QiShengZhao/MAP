"""Commerce catalog client for ERP-owned marketing consent/event DTOs."""
from __future__ import annotations

from fastapi import HTTPException

from MAPstore.runtime.service_client import CommerceServiceClient


class CommerceErpMarketingClient(CommerceServiceClient):
    url_setting = "COMMERCE_ERP_SERVICE_URL"

    def _require_remote(self) -> None:
        if not self.remote:
            raise HTTPException(503, "Commerce ERP marketing RPC unavailable")

    async def ingest_event(self, payload: dict) -> dict:
        self._require_remote()
        return await self._call(
            "POST", "/internal/erp/marketing/events", json=payload)

    async def record_email_consent(self, *, tenant_id: str, email: str,
                                   status: str, source: str) -> dict:
        self._require_remote()
        return await self._call(
            "PUT", "/internal/erp/marketing/email-consent",
            json={"tenant_id": tenant_id, "email": email,
                  "status": status, "source": source})


commerce_erp_marketing_client = CommerceErpMarketingClient()
