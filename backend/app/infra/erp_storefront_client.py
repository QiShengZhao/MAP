"""ERP storefront boundary client.

The catalog service uses this client for every website read/write.  Responses
are plain DTO dictionaries; no ERP model or ERP session crosses the boundary.
"""
from __future__ import annotations

from datetime import datetime

from fastapi import HTTPException

from app.infra.service_client import ServiceClient


class ErpStorefrontClient(ServiceClient):
    url_setting = "ERP_SERVICE_URL"

    def _require_remote(self) -> None:
        if not self.remote:
            # Storefront state belongs to ERP.  A Catalog process must never
            # turn a missing service URL into a local cross-database query.
            raise HTTPException(503, "ERP storefront RPC unavailable")

    async def resolve_site(self, *, tenant_id: str, site_code: str = "") -> dict | None:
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


erp_storefront_client = ErpStorefrontClient()
