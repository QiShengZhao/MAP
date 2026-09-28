"""Commerce-owned Catalog/Order client for ERP storefront DTO endpoints."""
from __future__ import annotations

from datetime import datetime

from fastapi import HTTPException

from MAPstore.runtime.service_client import CommerceServiceClient


class CommerceErpStorefrontClient(CommerceServiceClient):
    """ERP storefront RPC adapter. It never opens an ERP database session."""

    url_setting = "COMMERCE_ERP_SERVICE_URL"

    def _require_remote(self) -> None:
        if not self.remote:
            raise HTTPException(503, "Commerce ERP storefront RPC unavailable")

    async def product_images(self, *, tenant_id: str, product_id: str) -> list[dict]:
        self._require_remote()
        data = await self._call("GET", "/internal/erp/storefront/product-images",
                                params={"tenant_id": tenant_id,
                                        "product_id": product_id})
        return data["images"]

    async def resolve_site(self, *, tenant_id: str,
                           site_code: str = "") -> dict | None:
        self._require_remote()
        data = await self._call("GET", "/internal/erp/storefront/site",
                                params={"tenant_id": tenant_id,
                                        "site_code": site_code})
        return data.get("site")

    async def published_page(self, *, tenant_id: str, site_id: str,
                             slug: str) -> dict | None:
        self._require_remote()
        data = await self._call("GET", "/internal/erp/storefront/page",
                                params={"tenant_id": tenant_id,
                                        "site_id": site_id, "slug": slug})
        return data.get("page")

    async def storefront_pages(self, *, tenant_id: str,
                               site_id: str = "") -> list[dict]:
        self._require_remote()
        data = await self._call("GET", "/internal/erp/storefront/pages",
                                params={"tenant_id": tenant_id,
                                        "site_id": site_id})
        return data.get("pages", [])

    async def create_storefront_site(self, *, tenant_id: str,
                                     payload: dict) -> dict:
        self._require_remote()
        return await self._call("POST", "/internal/erp/storefront/sites",
                                params={"tenant_id": tenant_id}, json=payload)

    async def create_storefront_page(self, *, tenant_id: str,
                                     payload: dict) -> dict:
        self._require_remote()
        return await self._call("POST", "/internal/erp/storefront/pages",
                                params={"tenant_id": tenant_id}, json=payload)

    async def published_variants(self, *, tenant_id: str,
                                 page_id: str) -> list[dict]:
        self._require_remote()
        data = await self._call("GET", "/internal/erp/storefront/variants",
                                params={"tenant_id": tenant_id,
                                        "page_id": page_id})
        return data.get("variants", [])

    async def upsert_page_variant(self, *, tenant_id: str, page_id: str,
                                  variant_id: str, modules: list,
                                  traffic_pct: int, published: bool,
                                  starts_at: datetime | None = None,
                                  ends_at: datetime | None = None,
                                  label: str = "") -> dict:
        self._require_remote()
        return await self._call(
            "PUT", f"/internal/erp/storefront/pages/{page_id}/variants/{variant_id}",
            json={"tenant_id": tenant_id, "variant_id": variant_id,
                  "modules": modules, "traffic_pct": traffic_pct,
                  "published": published, "label": label,
                  "starts_at": starts_at.isoformat() if starts_at else None,
                  "ends_at": ends_at.isoformat() if ends_at else None})

    async def storefront_workspace(self, *, tenant_id: str, page_id: str,
                                   context: str) -> dict:
        self._require_remote()
        return await self._call(
            "GET", f"/internal/erp/storefront/pages/{page_id}/workspace",
            params={"tenant_id": tenant_id, "context": context})

    async def save_storefront_draft(self, *, tenant_id: str, page_id: str,
                                    context: str, actor_id: str,
                                    payload: dict) -> dict:
        self._require_remote()
        return await self._call(
            "PUT", f"/internal/erp/storefront/pages/{page_id}/draft",
            params={"tenant_id": tenant_id, "context": context,
                    "actor_id": actor_id}, json=payload)

    async def publish_storefront_draft(self, *, tenant_id: str, page_id: str,
                                       context: str, actor_id: str,
                                       payload: dict) -> dict:
        self._require_remote()
        return await self._call(
            "POST", f"/internal/erp/storefront/pages/{page_id}/publish",
            params={"tenant_id": tenant_id, "context": context,
                    "actor_id": actor_id}, json=payload)

    async def storefront_releases(self, *, tenant_id: str, page_id: str,
                                  offset: int = 0, limit: int = 50) -> dict:
        self._require_remote()
        return await self._call(
            "GET", f"/internal/erp/storefront/pages/{page_id}/releases",
            params={"tenant_id": tenant_id, "offset": offset, "limit": limit})

    async def storefront_release_diff(
            self, *, tenant_id: str, page_id: str, release_revision: int,
            base_release_revision: int | None = None) -> dict:
        self._require_remote()
        params = {"tenant_id": tenant_id}
        if base_release_revision is not None:
            params["base_release_revision"] = base_release_revision
        return await self._call(
            "GET", f"/internal/erp/storefront/pages/{page_id}/releases/"
            f"{release_revision}/diff", params=params)

    async def storefront_publication_log(self, *, tenant_id: str, page_id: str,
                                         offset: int = 0,
                                         limit: int = 100) -> dict:
        self._require_remote()
        return await self._call(
            "GET", f"/internal/erp/storefront/pages/{page_id}/publication-log",
            params={"tenant_id": tenant_id, "offset": offset,
                    "limit": limit})

    async def storefront_schedules(self, *, tenant_id: str, page_id: str,
                                   offset: int = 0, limit: int = 50,
                                   status: str = "") -> dict:
        self._require_remote()
        return await self._call(
            "GET", f"/internal/erp/storefront/pages/{page_id}/schedules",
            params={"tenant_id": tenant_id, "offset": offset,
                    "limit": limit, "status": status})

    async def cancel_storefront_schedule(self, *, tenant_id: str, page_id: str,
                                         schedule_id: str,
                                         actor_id: str) -> dict:
        self._require_remote()
        return await self._call(
            "POST", f"/internal/erp/storefront/pages/{page_id}/schedules/"
            f"{schedule_id}/cancel",
            params={"tenant_id": tenant_id, "actor_id": actor_id})

    async def restore_storefront_release(self, *, tenant_id: str, page_id: str,
                                         actor_id: str,
                                         payload: dict) -> dict:
        self._require_remote()
        return await self._call(
            "POST", f"/internal/erp/storefront/pages/{page_id}/restore",
            params={"tenant_id": tenant_id, "actor_id": actor_id},
            json=payload)

    async def schedule_storefront_release(self, *, tenant_id: str, page_id: str,
                                          context: str, actor_id: str,
                                          payload: dict) -> dict:
        self._require_remote()
        return await self._call(
            "POST", f"/internal/erp/storefront/pages/{page_id}/schedule",
            params={"tenant_id": tenant_id, "context": context,
                    "actor_id": actor_id}, json=payload)

    async def create_storefront_preview(self, *, tenant_id: str, page_id: str,
                                        context: str, actor_id: str,
                                        payload: dict) -> dict:
        self._require_remote()
        return await self._call(
            "POST", f"/internal/erp/storefront/pages/{page_id}/preview",
            params={"tenant_id": tenant_id, "context": context,
                    "actor_id": actor_id}, json=payload)

    async def revoke_storefront_preview(self, *, tenant_id: str, page_id: str,
                                        preview_id: str) -> dict:
        self._require_remote()
        return await self._call(
            "DELETE", f"/internal/erp/storefront/pages/{page_id}/previews/"
            f"{preview_id}", params={"tenant_id": tenant_id})

    async def storefront_preview(self, *, token: str) -> dict:
        self._require_remote()
        return await self._call("GET", "/internal/erp/storefront/preview",
                                params={"token": token})

    async def sale_readiness(self, *, tenant_id: str, country: str,
                             lines: list[dict]) -> dict:
        self._require_remote()
        return await self._call(
            "POST", "/internal/erp/storefront/sale-readiness",
            json={"tenant_id": tenant_id, "country": country, "lines": lines})

    async def delivery_file(self, *, tenant_id: str, key: str) -> dict:
        self._require_remote()
        return await self._call(
            "POST", "/internal/erp/storefront/delivery-file",
            json={"tenant_id": tenant_id, "key": key})

    async def verify_document(self, *, tenant_id: str, key: str) -> dict:
        self._require_remote()
        return await self._call(
            "POST", "/internal/erp/storefront/verify-document",
            json={"tenant_id": tenant_id, "key": key})

    async def lot_availability(self, *, tenant_id: str, product_id: str,
                               variant_id: str, shelf_days: int) -> dict:
        self._require_remote()
        return await self._call(
            "GET", "/internal/erp/storefront/lot-availability",
            params={"tenant_id": tenant_id, "product_id": product_id,
                    "variant_id": variant_id, "shelf_days": shelf_days})


commerce_erp_storefront_client = CommerceErpStorefrontClient()
