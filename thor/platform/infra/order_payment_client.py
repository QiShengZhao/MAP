"""Remote-only transitional callbacks from Thor billing URLs to Commerce Order.

Order is the sole payment-state authority. These calls never open an Order DB
session locally and never retry writes with an unknown upstream outcome.
"""
from __future__ import annotations

import httpx
from fastapi import HTTPException

from thor.platform.infra.service_client import CommerceConnectorClient


_WEBHOOK_TIMEOUT = httpx.Timeout(15.0, connect=2.0)


class OrderPaymentClient(CommerceConnectorClient):
    url_setting = "ORDER_SERVICE_URL"

    def _require_owner(self) -> None:
        if not self.remote:
            raise HTTPException(503, "Commerce Order payment authority unavailable")
        self._credential_headers()

    async def claim_webhook_event(self, *, provider: str, event_id: str,
                                  event_type: str = "") -> bool:
        self._require_owner()
        data = await self._call(
            "POST", "/internal/orders/webhook-events/claim",
            json={"provider": provider, "event_id": event_id,
                  "event_type": event_type})
        return bool(data.get("claimed"))

    async def confirm_payment(self, order_no: str, payment_ref: str, *,
                              tenant_id: str = "", db=None) -> bool:
        del db  # Legacy Thor callback supplies a PLATFORM session, never Order.
        self._require_owner()
        data = await self._call(
            "POST", "/internal/orders/payment/confirm",
            json={"order_no": order_no, "payment_ref": payment_ref,
                  "tenant_id": tenant_id})
        return bool(data.get("found"))

    async def stripe_webhook(self, payload: bytes,
                             signature: str) -> tuple[int, str]:
        self._require_owner()
        try:
            async with httpx.AsyncClient(timeout=_WEBHOOK_TIMEOUT,
                                         trust_env=False) as client:
                response = await client.post(
                    f"{self.base_url}/internal/orders/payment/stripe-webhook",
                    content=payload,
                    headers={**self._credential_headers(),
                             "stripe-signature": signature,
                             "content-type": "application/json"})
        except httpx.HTTPError as exc:
            raise HTTPException(
                503, "Commerce Order payment authority unavailable") from exc
        return response.status_code, response.text


order_payment_client = OrderPaymentClient()
