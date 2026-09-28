"""Commerce Order client for ERP-owned customer membership DTOs."""
from fastapi import HTTPException

from MAPstore.runtime.service_client import CommerceServiceClient


class CommerceErpCustomerClient(CommerceServiceClient):
    url_setting = "COMMERCE_ERP_SERVICE_URL"

    async def member_tier(self, *, tenant_id: str, user_id: str) -> str:
        if not tenant_id or not user_id:
            return ""
        if not self.remote:
            raise HTTPException(503, "Commerce ERP customer RPC unavailable")
        data = await self._call(
            "GET", "/internal/erp/customers/member-tier",
            params={"tenant_id": tenant_id, "user_id": user_id})
        return str(data.get("tier") or "").strip().lower()


erp_customer_client = CommerceErpCustomerClient()
