"""Read-only RPC client for ERP-owned customer membership facts."""
from __future__ import annotations

from fastapi import HTTPException

from thor.platform.infra.service_client import ServiceClient


class ErpCustomerClient(ServiceClient):
    url_setting = "ERP_SERVICE_URL"

    async def member_tier(self, *, tenant_id: str, user_id: str) -> str:
        """Return the authoritative tier, or an empty string for no profile.

        The order service deliberately has no local ORM fallback: customer
        profiles belong to ERP and a shared-database shortcut would break as
        soon as the services are deployed separately.
        """
        if not tenant_id or not user_id:
            return ""
        if not self.remote:
            raise HTTPException(503, "ERP customer RPC unavailable")
        data = await self._call(
            "GET", "/internal/erp/customers/member-tier",
            params={"tenant_id": tenant_id, "user_id": user_id})
        return str(data.get("tier") or "").strip().lower()


erp_customer_client = ErpCustomerClient()
