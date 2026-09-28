"""Commerce-owned DTO client for Commerce ERP event RPCs."""
from __future__ import annotations

import logging

import httpx
from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder

from MAPstore.core.config import settings
from MAPstore.core.trace import get_trace_id

log = logging.getLogger("commerce.erp_events_client")
_TIMEOUT = httpx.Timeout(5.0, connect=2.0)


class CommerceErpEventsClient:
    """Send Commerce-owned event/audit DTOs to the ERP service boundary."""

    @property
    def base_url(self) -> str:
        return (settings.COMMERCE_ERP_SERVICE_URL or "").rstrip("/")

    async def _call(self, method: str, path: str, *, json: dict) -> dict:
        if not self.base_url:
            raise HTTPException(503, "Commerce ERP events RPC unavailable")
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                response = await client.request(
                    method, f"{self.base_url}{path}",
                    headers={"X-Internal-Token": settings.INTERNAL_TOKEN},
                    json=jsonable_encoder(json))
        except httpx.HTTPError as exc:
            log.error("Commerce ERP events RPC failed: %s %s (%s)",
                      method, path, exc)
            raise HTTPException(503, "Commerce ERP events RPC unavailable") from exc
        if response.status_code >= 500:
            raise HTTPException(503, "Commerce ERP events RPC unavailable")
        if response.status_code >= 400:
            detail = response.json().get("detail", response.text)
            raise HTTPException(response.status_code, detail)
        return response.json() if response.content else {}

    async def enqueue_price_changed(
            self, *, tenant_id: str, product_id: str, old_cents: int,
            new_cents: int, variant_id: str = "", currency: str = "",
            source: str = "") -> bool:
        result = await self._call(
            "POST", "/internal/erp/events/price-changed",
            json={"tenant_id": tenant_id, "product_id": product_id,
                  "variant_id": variant_id, "old_cents": old_cents,
                  "new_cents": new_cents, "currency": currency,
                  "source": source})
        return bool(result.get("enqueued"))

    async def record_audit(
            self, *, tenant_id: str, actor_id: str, actor_kind: str,
            action: str, entity_type: str = "", entity_id: str = "",
            before: dict | None = None, after: dict | None = None,
            metadata: dict | None = None) -> str:
        audit_metadata = dict(metadata or {})
        request_id = get_trace_id()
        if request_id:
            audit_metadata.setdefault("request_id", request_id)
        result = await self._call(
            "POST", "/internal/erp/events/audit",
            json={"tenant_id": tenant_id, "actor_id": actor_id,
                  "actor_kind": actor_kind, "action": action,
                  "entity_type": entity_type, "entity_id": entity_id,
                  "before": before or {}, "after": after or {},
                  "metadata": audit_metadata})
        return str(result.get("id", ""))


commerce_erp_events_client = CommerceErpEventsClient()
