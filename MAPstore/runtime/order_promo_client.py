"""Commerce Catalog client for Order-owned promotion-rule DTOs."""
from __future__ import annotations

from fastapi import HTTPException

from MAPstore.runtime.service_client import CommerceServiceClient


class CommerceOrderPromoClient(CommerceServiceClient):
    """Read promotional rules through the Order owner API only."""

    url_setting = "COMMERCE_ORDER_SERVICE_URL"

    async def promo_rules(self, tenant_id: str) -> list[dict]:
        if not self.remote:
            raise HTTPException(503, "Commerce Order service URL unavailable")
        data = await self._call(
            "GET", "/internal/orders/promo-rules",
            params={"tenant_id": tenant_id})
        return data.get("rules", [])


commerce_order_promo_client = CommerceOrderPromoClient()
