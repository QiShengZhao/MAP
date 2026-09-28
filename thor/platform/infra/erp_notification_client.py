"""DTO-only client for the ERP-owned notification outbox."""
from __future__ import annotations

from fastapi import HTTPException

from thor.platform.infra.service_client import CommerceConnectorClient


class ErpNotificationClient(CommerceConnectorClient):
    url_setting = "ERP_SERVICE_URL"

    async def enqueue(self, *, tenant_id: str, user_id: str = "",
                      contact_id: str = "", recipient: str = "",
                      subject: str = "", body: str = "",
                      idempotency_key: str, payload: dict | None = None,
                      channel: str = "") -> list[dict]:
        if not self.remote:
            raise HTTPException(503, "ERP notification RPC unavailable")
        data = await self._call(
            "POST", "/internal/erp/notifications/enqueue",
            json={"tenant_id": tenant_id, "user_id": user_id,
                  "contact_id": contact_id, "recipient": recipient,
                  "subject": subject, "body": body,
                  "idempotency_key": idempotency_key,
                  "payload": payload or {}, "channel": channel})
        return list(data.get("messages", []))


erp_notification_client = ErpNotificationClient()
