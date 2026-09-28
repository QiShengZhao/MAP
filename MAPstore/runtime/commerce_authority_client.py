"""Commerce-owned identity and storefront DTO facade; never calls Thor."""
from __future__ import annotations

from urllib.parse import quote

from fastapi import HTTPException

from MAPstore.runtime.service_client import CommerceServiceClient


class CommerceAuthorityClient(CommerceServiceClient):
    url_setting = "COMMERCE_CATALOG_SERVICE_URL"

    @staticmethod
    def _identity():
        from MAPstore.runtime.identity_client import commerce_identity_owner_client
        return commerce_identity_owner_client

    async def platform_tenant_id(self, db=None) -> str:
        return await self._identity().platform_tenant_id()

    async def user_brief(self, user_id: str, db=None) -> dict:
        return await self._identity().user_brief(user_id)

    async def erp_identity(self, user_id: str, tenant_id: str, db=None,
                           *, enforce_scope: bool = True) -> dict:
        return await self._identity().erp_identity(user_id, tenant_id,
                                                   enforce_scope=enforce_scope)

    async def seller_shop_by_tenant(self, tenant_id: str, db=None) -> dict:
        if not tenant_id:
            return {"exists": False, "tenant_id": ""}
        return await self._call("GET", "/internal/catalog/shops/by-tenant/" +
                                quote(tenant_id, safe=""))

    async def seller_shop_by_slug(self, slug: str, db=None) -> dict:
        if not slug:
            return {"exists": False, "store_slug": ""}
        return await self._call("GET", "/internal/catalog/shops/by-slug/" +
                                quote(slug, safe=""))

    async def list_active_seller_shops(self, db=None) -> list[dict]:
        result = await self._call("GET", "/internal/catalog/shops")
        if not isinstance(result, list):
            raise HTTPException(502, "Commerce Catalog shops response invalid")
        return result

    async def ensure_platform_shop(self, db=None) -> dict:
        return await self._call("POST", "/internal/catalog/shops/ensure-self")

    async def ensure_self_operated_shop(self, tenant_id: str, db=None) -> dict:
        return await self._call("POST", "/internal/catalog/shops/ensure-self", json={"tenant_id": tenant_id})

    async def apply_seller_shop(self, *, tenant_id: str, actor_id: str,
                                store_name: str, store_slug: str, store_logo: str = "",
                                description: str = "", contact_email: str = "",
                                names: dict | None = None, actor_kind: str = "user", db=None) -> dict:
        return await self._call("POST", "/internal/catalog/shops/apply", json={
            "tenant_id": tenant_id, "actor_id": actor_id, "actor_kind": actor_kind,
            "store_name": store_name, "store_slug": store_slug, "store_logo": store_logo,
            "description": description, "contact_email": contact_email, "names": names or {}})


commerce_authority_client = CommerceAuthorityClient()
