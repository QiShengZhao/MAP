"""Commerce-owned, HTTP-only client for Order owner DTO endpoints."""
from __future__ import annotations

from fastapi import HTTPException

from MAPstore.core.dto import ns
from MAPstore.runtime.service_client import CommerceServiceClient


class CommerceOrderClient(CommerceServiceClient):
    url_setting = "COMMERCE_ORDER_SERVICE_URL"

    def _require_order(self) -> None:
        if not self.remote:
            raise HTTPException(503, "Commerce Order service URL unavailable")

    async def product_has_open_orders(self, product_id: str) -> bool:
        self._require_order()
        data = await self._call(
            "GET", f"/internal/orders/products/{product_id}/open-orders")
        return bool(data.get("has_open_orders"))

    async def variant_has_open_orders(self, variant_id: str) -> bool:
        self._require_order()
        data = await self._call(
            "GET", f"/internal/orders/variants/{variant_id}/open-orders")
        return bool(data.get("has_open_orders"))

    async def promo_rules(self, tenant_id: str, db=None) -> list[dict]:
        self._require_order()
        data = await self._call(
            "GET", "/internal/orders/promo-rules", params={"tenant_id": tenant_id})
        return data.get("rules", [])

    async def create_promo_rule(self, payload: dict, db=None) -> dict:
        self._require_order()
        return await self._call("POST", "/internal/orders/promo-rules",
                                json=dict(payload))

    async def set_promo_active(self, rule_id: str, tenant_id: str,
                               active: bool, db=None) -> dict | None:
        self._require_order()
        try:
            return await self._call(
                "PATCH", f"/internal/orders/promo-rules/{rule_id}/active",
                json={"tenant_id": tenant_id, "active": active})
        except HTTPException as exc:
            if exc.status_code == 404:
                return None
            raise

    async def update_promo_rule(self, rule_id: str, payload: dict,
                                db=None) -> dict | None:
        self._require_order()
        try:
            return await self._call(
                "PUT", f"/internal/orders/promo-rules/{rule_id}",
                json=dict(payload))
        except HTTPException as exc:
            if exc.status_code == 404:
                return None
            raise

    async def tenant_orders(self, tenant_id: str, *, since=None,
                            limit: int = 50, db=None) -> list[dict]:
        self._require_order()
        params = {"tenant_id": tenant_id, "limit": limit}
        if since is not None:
            params["since"] = since.isoformat()
        data = await self._call("GET", "/internal/orders/tenant-orders",
                                params=params)
        return data.get("orders", [])

    async def delivered_items(self, user_id: str, db=None) -> list[dict]:
        self._require_order()
        data = await self._call(
            "GET", f"/internal/orders/delivered-items/{user_id}")
        return data["items"]

    async def review_item(self, order_item_id: str, user_id: str,
                          db=None) -> dict | None:
        self._require_order()
        try:
            return await self._call(
                "GET", f"/internal/orders/review-item/{order_item_id}",
                params={"user_id": user_id})
        except HTTPException as exc:
            if exc.status_code == 404:
                return None
            raise

    async def order_nos(self, order_ids: list[str], db=None) -> dict[str, str]:
        ids = [value for value in dict.fromkeys(order_ids) if value]
        if not ids:
            return {}
        self._require_order()
        data = await self._call(
            "POST", "/internal/orders/order-nos", json={"order_ids": ids})
        return data["order_nos"]

    async def market_zone(self, *, tenant_id: str, product_zone_id: str = "",
                          country: str = "", zone_id: str = "", db=None):
        self._require_order()
        data = await self._call("GET", "/internal/orders/market-zone", params={
            "tenant_id": tenant_id, "product_zone_id": product_zone_id,
            "country": country, "zone_id": zone_id})
        return ns(data.get("zone"))

    async def tax_rule(self, *, tenant_id: str, country: str = "", db=None):
        self._require_order()
        data = await self._call("GET", "/internal/orders/tax-rule", params={
            "tenant_id": tenant_id, "country": country})
        return ns(data.get("rule"))

    async def order_brief(self, order_id: str, db=None) -> dict | None:
        if not order_id:
            return None
        self._require_order()
        try:
            return await self._call("GET", f"/internal/orders/{order_id}/brief")
        except HTTPException as exc:
            if exc.status_code == 404:
                return None
            raise

    async def order_brief_for_user(self, order_id: str, tenant_id: str,
                                   user_id: str, db=None) -> dict | None:
        self._require_order()
        try:
            return await self._call(
                "GET", f"/internal/orders/{order_id}/brief",
                params={"tenant_id": tenant_id, "user_id": user_id})
        except HTTPException as exc:
            if exc.status_code == 404:
                return None
            raise

    async def verify_guest_order(self, order_no: str, token: str,
                                 db=None) -> dict | None:
        self._require_order()
        try:
            return await self._call(
                "POST", "/internal/orders/verify-guest",
                json={"order_no": order_no, "token": token})
        except HTTPException as exc:
            if exc.status_code == 404:
                return None
            raise


OrderClient = CommerceOrderClient
order_client = CommerceOrderClient()
