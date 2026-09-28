"""DTO-only client for the ERP-owned domain-event outbox."""
from __future__ import annotations

from fastapi import HTTPException

from thor.platform.infra.service_client import CommerceConnectorClient
from thor.platform.infra.trace import get_trace_id


class ErpEventsClient(CommerceConnectorClient):
    """Call the ERP authority without opening an ERP session locally."""

    url_setting = "ERP_SERVICE_URL"

    def _require_remote(self) -> None:
        if not self.remote:
            raise HTTPException(503, "ERP events RPC unavailable")

    async def dead_letters(self, *, tenant_id: str,
                           limit: int = 100) -> list[dict]:
        self._require_remote()
        data = await self._call(
            "GET", "/internal/erp/events/dead",
            params={"tenant_id": tenant_id, "limit": limit})
        return list(data.get("events", []))

    async def audit_events(self, *, tenant_id: str = "",
                           actor_kind: str = "",
                           limit: int = 200) -> list[dict]:
        """Read ERP audit DTOs; the platform must never query the ERP table."""
        self._require_remote()
        data = await self._call(
            "GET", "/internal/erp/events/audit",
            params={"tenant_id": tenant_id, "actor_kind": actor_kind,
                    "limit": limit})
        return list(data.get("events", []))

    async def replay(self, *, tenant_id: str, event_id: str) -> bool:
        self._require_remote()
        data = await self._call(
            "POST", f"/internal/erp/events/dead/{event_id}/replay",
            json={"tenant_id": tenant_id})
        return bool(data.get("replayed"))

    async def enqueue_price_changed(
            self, *, tenant_id: str, product_id: str, old_cents: int,
            new_cents: int, variant_id: str = "", currency: str = "",
            source: str = "") -> bool:
        self._require_remote()
        data = await self._call(
            "POST", "/internal/erp/events/price-changed",
            json={"tenant_id": tenant_id, "product_id": product_id,
                  "variant_id": variant_id, "old_cents": old_cents,
                  "new_cents": new_cents, "currency": currency,
                  "source": source})
        return bool(data.get("enqueued"))

    async def enqueue_decision_settled(
            self, *, tenant_id: str, decision_id: str,
            idempotency_key: str, payload: dict) -> bool:
        """Hand one frozen outcome DTO to the ERP-owned event outbox.

        The caller keeps its own durable relay row until this RPC succeeds;
        the ERP endpoint is idempotent on ``tenant_id + idempotency_key`` so a
        response lost after commit is safe to retry.
        """
        self._require_remote()
        data = await self._call(
            "POST", "/internal/erp/events/decision-settled",
            json={"tenant_id": tenant_id, "decision_id": decision_id,
                  "idempotency_key": idempotency_key,
                  "payload": payload})
        return bool(data.get("enqueued"))

    async def record_audit(self, *, tenant_id: str, actor_id: str,
                           actor_kind: str, action: str,
                           entity_type: str = "", entity_id: str = "",
                           before: dict | None = None,
                           after: dict | None = None,
                           metadata: dict | None = None) -> str:
        """Persist one audit DTO in the ERP-owned audit store.

        Platform facades use this only after an owner mutation has already
        succeeded.  Callers must treat transport failures as audit-delivery
        failures, never as a reason to report the completed owner mutation as
        failed (which would invite an unsafe retry).
        """
        self._require_remote()
        audit_metadata = dict(metadata or {})
        request_id = get_trace_id()
        if request_id:
            audit_metadata.setdefault("request_id", request_id)
        data = await self._call(
            "POST", "/internal/erp/events/audit",
            json={"tenant_id": tenant_id, "actor_id": actor_id,
                  "actor_kind": actor_kind, "action": action,
                  "entity_type": entity_type, "entity_id": entity_id,
                  "before": before or {}, "after": after or {},
                  "metadata": audit_metadata})
        return str(data.get("id", ""))


erp_events_client = ErpEventsClient()
