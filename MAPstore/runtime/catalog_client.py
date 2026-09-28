"""Commerce-owned, DTO-only Catalog owner client.

Every operation crosses Catalog's authenticated internal API. The optional
legacy ``db`` keyword is accepted while call sites are being cleaned up, but
is deliberately never used for local ORM fallback.
"""
from __future__ import annotations

from types import SimpleNamespace
from urllib.parse import quote

from fastapi import HTTPException

from MAPstore.runtime.service_client import CommerceServiceClient


def ns(value):
    return SimpleNamespace(**value) if isinstance(value, dict) else value


class CommerceCatalogClient(CommerceServiceClient):
    url_setting = "COMMERCE_CATALOG_SERVICE_URL"

    def _require_remote(self) -> None:
        if not self.remote:
            raise HTTPException(503, "Commerce Catalog service URL unavailable")

    async def categories(self, tenant_id: str, db=None) -> list[dict]:
        self._require_remote()
        data = await self._call("GET", f"/internal/catalog/categories/{tenant_id}")
        return data.get("categories", [])

    async def collection_product_ids(self, tenant_id: str, handle: str,
                                     db=None) -> dict:
        self._require_remote()
        return await self._call(
            "GET", f"/internal/catalog/collections/{quote(handle, safe='')}",
            params={"tenant_id": tenant_id})

    async def create_product(self, payload: dict, db=None) -> dict:
        self._require_remote()
        return await self._call(
            "POST", "/internal/catalog/products/create",
            json={"tenant_id": payload["tenant_id"], "product": payload,
                  "operation_id": payload.get("operation_id", "")})

    async def list_products(self, *, tenant_id: str, keyword: str = "",
                            category_id: str = "", active: bool | None = None,
                            product_ids: list[str] | None = None,
                            low_stock_only: bool = False, page: int = 1,
                            page_size: int = 20, db=None) -> dict:
        self._require_remote()
        return await self._call("POST", "/internal/catalog/products/list", json={
            "tenant_id": tenant_id, "keyword": keyword,
            "category_id": category_id, "active": active,
            "product_ids": product_ids, "low_stock_only": low_stock_only,
            "page": page, "page_size": page_size})

    async def update_product(self, *, tenant_id: str, product_id: str,
                             patch: dict, operation_id: str = "", db=None) -> dict:
        self._require_remote()
        return await self._call("POST", "/internal/catalog/products/update", json={
            "tenant_id": tenant_id, "product_id": product_id,
            "patch": patch, "operation_id": operation_id})

    async def batch_products(self, *, tenant_id: str, action: str, ids: list[str],
                             category_id: str = "", price_cents: int | None = None,
                             currency: str = "", operation_id: str = "",
                             db=None) -> dict:
        self._require_remote()
        return await self._call("POST", "/internal/catalog/products/batch", json={
            "tenant_id": tenant_id, "action": action, "ids": ids,
            "category_id": category_id, "price_cents": price_cents,
            "currency": currency, "operation_id": operation_id})

    async def upsert_product_draft(self, *, tenant_id: str, payload: dict,
                                   previous_product_id: str = "",
                                   proposed_update: bool = False,
                                   operation_id: str = "", db=None) -> dict:
        self._require_remote()
        return await self._call("POST", "/internal/catalog/products/draft", json={
            "tenant_id": tenant_id, "payload": payload,
            "previous_product_id": previous_product_id,
            "proposed_update": proposed_update, "operation_id": operation_id})

    async def import_products(self, *, tenant_id: str, rows: list[dict],
                              source: str, db=None) -> dict:
        self._require_remote()
        return await self._call("POST", "/internal/catalog/products/import", json={
            "tenant_id": tenant_id, "source": source, "rows": rows})

    async def preview_product_import(self, *, tenant_id: str, source: str,
                                     external_ids: list[str], db=None) -> dict:
        self._require_remote()
        return await self._call(
            "POST", "/internal/catalog/products/import/preview",
            json={"tenant_id": tenant_id, "source": source,
                  "external_ids": external_ids})

    async def import_product_drafts(self, *, tenant_id: str, source: str,
                                    rows: list[dict], update_existing: bool = False,
                                    db=None) -> dict:
        self._require_remote()
        return await self._call(
            "POST", "/internal/catalog/products/import/drafts",
            json={"tenant_id": tenant_id, "source": source, "rows": rows,
                  "update_existing": update_existing})

    async def tenant_products(self, tenant_id: str, *, limit: int = 200,
                              offset: int = 0, include_inactive: bool = True,
                              db=None) -> list[dict]:
        params = {"tenant_id": tenant_id, "limit": limit,
                  "include_inactive": include_inactive}
        if offset:
            params["offset"] = offset
        self._require_remote()
        data = await self._call("GET", "/internal/catalog/products", params=params)
        return data.get("products", [])

    async def tenant_products_page(self, tenant_id: str, *, limit: int = 200,
                                   offset: int = 0,
                                   include_inactive: bool = True,
                                   db=None) -> dict:
        self._require_remote()
        return await self._call("GET", "/internal/catalog/products", params={
            "tenant_id": tenant_id, "limit": limit, "offset": offset,
            "include_inactive": include_inactive})

    async def inventory_page(self, tenant_id: str, *, page: int = 1,
                             page_size: int = 100,
                             include_inactive: bool = False, db=None) -> dict:
        self._require_remote()
        return await self._call("GET", "/internal/catalog/inventory", params={
            "tenant_id": tenant_id, "page": page, "page_size": page_size,
            "include_inactive": include_inactive})

    async def tenant_inventory(self, tenant_id: str, **kwargs) -> dict:
        return await self.inventory_page(tenant_id, **kwargs)

    async def list_inventory(self, tenant_id: str, **kwargs) -> dict:
        return await self.inventory_page(tenant_id, **kwargs)

    async def products_brief(self, product_ids: list[str], db=None) -> dict:
        ids = [value for value in dict.fromkeys(product_ids) if value]
        if not ids:
            return {}
        self._require_remote()
        data = await self._call("POST", "/internal/catalog/products-brief",
                                json={"product_ids": ids})
        return {row["id"]: ns(row) for row in data.get("products", [])}

    async def variants_brief(self, product_ids: list[str], db=None) -> dict:
        ids = [value for value in dict.fromkeys(product_ids) if value]
        if not ids:
            return {}
        self._require_remote()
        data = await self._call("POST", "/internal/catalog/variants-brief",
                                json={"product_ids": ids})
        result: dict[str, list[SimpleNamespace]] = {}
        for row in data.get("variants", []):
            result.setdefault(row["product_id"], []).append(ns(row))
        return result

    async def product(self, *, tenant_id: str, product_id: str, db=None) -> dict | None:
        row = (await self.products_brief([product_id], db=db)).get(product_id)
        if row is None or getattr(row, "tenant_id", "") != tenant_id:
            return None
        return vars(row)

    async def delete_product(self, *, tenant_id: str, product_id: str,
                             operation_id: str = "", db=None) -> dict:
        self._require_remote()
        return await self._call(
            "DELETE", f"/internal/catalog/products/{product_id}",
            params={"tenant_id": tenant_id, "operation_id": operation_id})

    async def variants(self, *, tenant_id: str, product_ids: list[str],
                       include_inactive: bool = True, db=None) -> list[dict]:
        self._require_remote()
        data = await self._call("POST", "/internal/catalog/variants/list", json={
            "tenant_id": tenant_id, "product_ids": product_ids,
            "include_inactive": include_inactive})
        return data.get("variants", [])

    async def variant(self, *, tenant_id: str, variant_id: str, db=None) -> dict:
        self._require_remote()
        data = await self._call("GET", f"/internal/catalog/variants/{variant_id}",
                                params={"tenant_id": tenant_id})
        return data["variant"]

    async def create_variant(self, *, tenant_id: str, product_id: str,
                             payload: dict, db=None) -> dict:
        self._require_remote()
        return await self._call(
            "POST", f"/internal/catalog/products/{product_id}/variants",
            json={**payload, "tenant_id": tenant_id})

    async def update_variant_schema(self, *, tenant_id: str, product_id: str,
                                    payload: dict) -> dict:
        self._require_remote()
        return await self._call(
            "POST", f"/internal/catalog/products/{product_id}/variant-schema",
            json={**payload, "tenant_id": tenant_id})

    async def create_variant_matrix(self, *, tenant_id: str, product_id: str,
                                    option_names: list[str], variants: list[dict],
                                    db=None) -> dict:
        self._require_remote()
        return await self._call(
            "POST", f"/internal/catalog/products/{product_id}/variants/matrix",
            json={"tenant_id": tenant_id, "option_names": option_names,
                  "variants": variants})

    async def update_variant(self, *, tenant_id: str, product_id: str,
                             variant_id: str, payload: dict, db=None) -> dict:
        self._require_remote()
        return await self._call(
            "PUT", f"/internal/catalog/products/{product_id}/variants/{variant_id}",
            json={**payload, "tenant_id": tenant_id})

    async def delete_variant(self, *, tenant_id: str, product_id: str,
                             variant_id: str, db=None) -> dict:
        self._require_remote()
        return await self._call(
            "DELETE", f"/internal/catalog/products/{product_id}/variants/{variant_id}",
            params={"tenant_id": tenant_id})

    async def product_stats(self, *, tenant_id: str, db=None) -> dict:
        self._require_remote()
        return await self._call("GET", "/internal/catalog/products/stats",
                                params={"tenant_id": tenant_id})

    async def low_stock(self, *, tenant_id: str, limit: int = 200, db=None) -> dict:
        self._require_remote()
        return await self._call("GET", "/internal/catalog/products/low-stock",
                                params={"tenant_id": tenant_id, "limit": limit})

    async def shipping_zone_references(self, *, tenant_id: str,
                                       zone_id: str) -> dict:
        self._require_remote()
        return await self._call(
            "GET", f"/internal/catalog/shipping-zones/{zone_id}/references",
            params={"tenant_id": tenant_id})

    async def adjust_stock_delta(self, *, tenant_id: str, product_id: str,
                                 variant_id: str = "", delta: int,
                                 reason: str = "", ref_id: str = "",
                                 fulfill_reserved: bool = False, db=None) -> dict:
        if delta == 0:
            return {"ok": True, "deduplicated": True}
        self._require_remote()
        return await self._call("POST", "/internal/catalog/stock/adjust", json={
            "tenant_id": tenant_id,
            "lines": [{"product_id": product_id, "variant_id": variant_id,
                       "qty": abs(delta)}],
            "release": delta > 0, "fulfill_reserved": fulfill_reserved,
            "inventory_delta": not fulfill_reserved, "idempotency_key": ref_id})

    async def fx_rates(self, db=None) -> dict[str, float]:
        self._require_remote()
        data = await self._call("GET", "/internal/catalog/fx-rates")
        return {str(key).upper(): float(value)
                for key, value in data.get("rates", {}).items()}

    async def zone_price(self, product_id: str, zone_id: str, db=None):
        self._require_remote()
        data = await self._call("GET", "/internal/catalog/zone-price",
                                params={"product_id": product_id,
                                        "zone_id": zone_id})
        return ns(data.get("price"))

    async def rating_summary(self, product_ids: list[str], db=None) -> dict:
        if not product_ids:
            return {}
        self._require_remote()
        data = await self._call("POST", "/internal/catalog/rating-summary",
                                json={"product_ids": product_ids})
        return data.get("ratings", {})

    async def products_search(self, tenant_id: str, *, query: str = "", db=None):
        self._require_remote()
        data = await self._call("GET", "/internal/catalog/products-search",
                                params={"tenant_id": tenant_id, "query": query})
        return {row["id"]: ns(row) for row in data.get("products", [])}

    async def bundle_lines(self, product_id: str, quantity: int, *,
                           tenant_id: str, db=None) -> list[dict]:
        self._require_remote()
        data = await self._call("POST", "/internal/catalog/bundle-lines", json={
            "product_id": product_id, "quantity": quantity,
            "tenant_id": tenant_id})
        return data.get("lines", [])

    async def bundle_snapshot(self, product_id: str, quantity: int, *,
                              tenant_id: str, db=None) -> dict:
        self._require_remote()
        data = await self._call("POST", "/internal/catalog/bundle-lines", json={
            "product_id": product_id, "quantity": quantity,
            "tenant_id": tenant_id})
        bundle = data.get("bundle") or {}
        return {"parent_id": bundle.get("parent_id", product_id),
                "bundle_version": bundle.get("bundle_version"),
                "composition_version": bundle.get("composition_version"),
                "components": list(bundle.get("components") or []),
                "lines": list(data.get("lines") or [])}

    async def adjust_stock(self, lines: list[dict], *, tenant_id: str,
                           release: bool = False, idempotency_key: str = "",
                           db=None) -> dict:
        self._require_remote()
        return await self._call("POST", "/internal/catalog/stock/adjust", json={
            "tenant_id": tenant_id, "lines": lines, "release": release,
            "idempotency_key": idempotency_key})

    async def swap_stock(self, *, tenant_id: str, release_lines: list[dict],
                         deduct_lines: list[dict], idempotency_key: str,
                         db=None) -> dict:
        if not idempotency_key:
            raise HTTPException(422, "stock swap idempotency key is required")
        self._require_remote()
        return await self._call("POST", "/internal/catalog/stock/swap", json={
            "tenant_id": tenant_id, "release_lines": release_lines,
            "deduct_lines": deduct_lines, "idempotency_key": idempotency_key})

    async def enqueue_review_invites(self, order: dict, items: list[dict],
                                     db=None) -> int:
        self._require_remote()
        data = await self._call("POST", "/internal/catalog/review-invites",
                                json={"order": order, "items": items})
        return int(data.get("written", 0))

    async def list_synonyms(self, tenant_id: str, db=None) -> list[dict]:
        self._require_remote()
        data = await self._call("GET", "/internal/catalog/search-synonyms",
                                params={"tenant_id": tenant_id})
        return data.get("synonyms", [])

    async def upsert_synonym(self, *, tenant_id: str, term: str,
                             aliases: list[str] | None = None, db=None) -> dict:
        self._require_remote()
        return await self._call("POST", "/internal/catalog/search-synonyms", json={
            "tenant_id": tenant_id, "term": term,
            "aliases": list(aliases or [])})

    async def delete_synonym(self, *, tenant_id: str, synonym_id: str,
                             db=None) -> dict:
        self._require_remote()
        return await self._call(
            "DELETE", f"/internal/catalog/search-synonyms/{synonym_id}",
            params={"tenant_id": tenant_id})


catalog_client = CommerceCatalogClient()
CatalogClient = CommerceCatalogClient
