"""Internal RPC client for ERP-owned marketing events and consent facts."""
from __future__ import annotations

from fastapi import HTTPException

from thor.platform.infra.service_client import ServiceClient


class ErpMarketingClient(ServiceClient):
    url_setting = "ERP_SERVICE_URL"

    def _require_remote(self) -> None:
        if not self.remote:
            raise HTTPException(503, "ERP marketing RPC unavailable")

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


erp_marketing_client = ErpMarketingClient()
