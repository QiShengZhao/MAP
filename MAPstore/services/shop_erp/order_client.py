"""ERP-facing client for the shop-order service.

``shop_erp`` consumes this module instead of importing order-domain ORM models.
Every method is an authenticated HTTP RPC. Missing ``ORDER_SERVICE_URL`` and
transport failures fail closed; this module never imports order implementation.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import HTTPException

from MAPstore.runtime.internal_service_auth import build_internal_context_headers
from MAPstore.runtime.service_client import CommerceServiceClient


class ErpOrderClient(CommerceServiceClient):
    """Value-DTO client for order-owned data and fulfillment workflows."""

    url_setting = "COMMERCE_ORDER_SERVICE_URL"

    async def _call(self, method: str, path: str, **kwargs) -> dict:
        if not self.base_url:
            raise HTTPException(503, "ORDER_SERVICE_URL is required")
        return await super()._call(method, path, **kwargs)

    @staticmethod
    def _time(value: datetime | str | None) -> str:
        return value.isoformat() if isinstance(value, datetime) else (value or "")

    @staticmethod
    def _after_sales_headers(*, method: str, path: str, tenant_id: str,
                             actor_id: str) -> dict[str, str]:
        return build_internal_context_headers(
            method=method, path=path, tenant_id=tenant_id,
            operator_id=actor_id)

    async def tenant_orders(self, tenant_id: str, *, since=None, until=None,
                            status: str = "", limit: int = 50, offset: int = 0,
                            db=None) -> list[dict]:
        params = {"tenant_id": tenant_id, "limit": limit}
        if offset:
            params["offset"] = offset
        if since:
            params["since"] = self._time(since)
        if until:
            params["until"] = self._time(until)
        if status:
            params["status"] = status
        data = await self._call("GET", "/internal/orders/tenant-orders",
                                params=params)
        return data.get("orders", [])

    async def tenant_orders_page(self, tenant_id: str, *, since=None,
                                 until=None, status: str = "", limit: int = 50,
                                 offset: int = 0, db=None) -> dict:
        """Fetch one bounded, tenant-owned page from Order.

        The page envelope is kept separate from ``tenant_orders`` so existing
        ERP callers that consume a list remain source-compatible while list
        and export views can expose total/has-more metadata without fetching
        an unbounded prefix and slicing it locally.  Use the ERP-specific
        Order owner RPC: unlike the narrow merchant projection it includes
        the user identity needed to resolve an authenticated buyer email at
        the Platform boundary, while still never exposing payment internals
        from this client to a browser.
        """
        params = {"tenant_id": tenant_id, "limit": limit}
        if offset:
            params["offset"] = offset
        if since:
            params["since"] = self._time(since)
        if until:
            params["until"] = self._time(until)
        if status:
            params["status"] = status
        return await self._call("GET", "/internal/orders/tenant-orders",
                                params=params)
    async def list_orders(self, tenant_id: str, **kwargs) -> list[dict]:
        return await self.tenant_orders(tenant_id, **kwargs)

    async def fulfillment_orders(self, tenant_id: str, **kwargs) -> list[dict]:
        return await self.tenant_orders(tenant_id, **kwargs)

    async def order_detail(self, order_id: str, tenant_id: str, *, db=None) -> dict:
        params = {"tenant_id": tenant_id}
        return await self._call("GET", f"/internal/orders/{order_id}/detail",
                                params=params)
    async def detail(self, order_id: str, tenant_id: str, *, db=None) -> dict:
        return await self.order_detail(order_id, tenant_id, db=db)

    async def order_stats(self, tenant_id: str, *, since=None, until=None,
                          product_ids: list[str] | None = None, db=None) -> dict:
        params = {"tenant_id": tenant_id}
        if since:
            params["since"] = self._time(since)
        if until:
            params["until"] = self._time(until)
        if product_ids:
            params["product_ids"] = ",".join(product_ids)
        return await self._call("GET", "/internal/orders/stats", params=params)
    async def stats(self, tenant_id: str, **kwargs) -> dict:
        return await self.order_stats(tenant_id, **kwargs)

    async def create_order_from_approved_quote(self, payload: dict, *,
                                               db=None) -> dict:
        """Create an unpaid B2B Order through the Order authority.

        The payload is a value snapshot assembled by ERP.  In a split
        deployment ``db`` is deliberately ignored; the Order service owns
        validation, inventory reservation, and its idempotency receipt.
        """
        if not self.base_url:
            raise HTTPException(503, "ORDER_SERVICE_URL is required")
        return await self._call("POST", "/internal/orders/b2b/approved-quote",
                                json=dict(payload))

    async def create_order_from_subscription_invoice(self, payload: dict, *,
                                                     db=None) -> dict:
        """Create an unpaid subscription invoice through Order authority."""
        if not self.base_url:
            raise HTTPException(503, "ORDER_SERVICE_URL is required")
        return await self._call(
            "POST", "/internal/orders/subscriptions/invoice",
            json=dict(payload))

    async def upsert_payment_method(self, tenant_id: str, payload: dict,
                                    *, db=None) -> dict:
        params = {"tenant_id": tenant_id}
        return await self._call("PUT", "/internal/orders/payment-methods",
                                params=params, json=dict(payload))
    async def list_payment_methods(self, tenant_id: str, *, country: str = "",
                                   currency: str = "", cod: bool | None = None,
                                   db=None) -> list[dict]:
        params = {"tenant_id": tenant_id, "country": country,
                  "currency": currency}
        if cod is not None:
            params["cod"] = cod
        return (await self._call("GET", "/internal/orders/payment-methods",
                                 params=params)).get("methods", [])

    async def payment_method_availability(self, tenant_id: str, *, country: str,
                                          currency: str, cod: bool | None = None,
                                          db=None) -> list[dict]:
        """Ask the Order authority for destination-scoped checkout eligibility."""
        params = {"tenant_id": tenant_id, "country": country,
                  "currency": currency}
        if cod is not None:
            params["cod"] = cod
        return (await self._call(
            "GET", "/internal/orders/payment-methods/availability",
            params=params)).get("methods", [])
    async def upsert_tax_rule(self, tenant_id: str, payload: dict, *,
                              db=None) -> dict:
        params = {"tenant_id": tenant_id}
        return await self._call("PUT", "/internal/orders/tax-rules",
                                params=params, json=dict(payload))
    async def list_tax_rules(self, tenant_id: str, *, country: str = "",
                             regime: str = "", db=None) -> list[dict]:
        params = {"tenant_id": tenant_id, "country": country,
                  "regime": regime}
        return (await self._call("GET", "/internal/orders/tax-rules",
                                 params=params)).get("rules", [])
    async def record_analytics(self, tenant_id: str, payload: dict, *,
                               source: str = "erp", db=None) -> dict:
        params = {"tenant_id": tenant_id, "source": source}
        return await self._call("POST", "/internal/orders/analytics/events",
                                params=params, json=dict(payload))
    async def analytics_overview(self, tenant_id: str, *, source: str,
                                 since=None, limit: int = 1000,
                                 platform_scope: bool = False,
                                 db=None) -> dict:
        params = {"tenant_id": tenant_id, "source": source, "limit": limit,
                  "platform_scope": platform_scope}
        if since:
            params["since"] = self._time(since)
        return await self._call("GET", "/internal/orders/analytics/overview",
                                params=params)

    async def merchant_funnel(self, tenant_id: str, *, days: int = 7,
                              market: str = "", since=None, until=None,
                              db=None) -> dict:
        params = {"tenant_id": tenant_id, "days": days}
        if market:
            params["market"] = market
        if since:
            params["since"] = self._time(since)
        if until:
            params["until"] = self._time(until)
        return await self._call(
            "GET", "/internal/orders/analytics/merchant-funnel",
            params=params)
    async def sales(self, tenant_id: str, *, since=None, until=None,
                    limit: int = 500, db=None) -> dict:
        params = {"tenant_id": tenant_id, "limit": limit}
        if since:
            params["since"] = self._time(since)
        if until:
            params["until"] = self._time(until)
        return await self._call("GET", "/internal/orders/sales", params=params)
    async def sales_trend(self, tenant_id: str, *, since=None, until=None,
                          db=None) -> dict:
        params = {"tenant_id": tenant_id}
        if since:
            params["since"] = self._time(since)
        if until:
            params["until"] = self._time(until)
        return await self._call("GET", "/internal/orders/sales-trend",
                                params=params)
    async def list_shipments(self, tenant_id: str, *, order_id: str = "",
                             status: str = "", q: str = "",
                             limit: int = 100, db=None) -> dict:
        params = {"tenant_id": tenant_id, "limit": limit}
        if order_id:
            params["order_id"] = order_id
        if status:
            params["status"] = status
        if q:
            params["q"] = q
        return await self._call("GET", "/internal/orders/shipments",
                                params=params)
    async def shipment_detail(self, shipment_id: str, tenant_id: str,
                              *, db=None) -> dict:
        params = {"tenant_id": tenant_id}
        return await self._call("GET", f"/internal/orders/shipments/{shipment_id}",
                                params=params)
    async def create_shipment(self, tenant_id: str, payload: dict, *, db=None) -> dict:
        body = dict(payload)
        params = {"tenant_id": tenant_id}
        return await self._call("POST", "/internal/orders/shipments",
                                params=params, json=body)
    async def update_shipment_status(self, shipment_id: str, tenant_id: str,
                                     status: str, *, db=None) -> dict:
        body = {"status": status}
        params = {"tenant_id": tenant_id}
        return await self._call(
            "POST", f"/internal/orders/shipments/{shipment_id}/status",
            params=params, json=body)
    async def shipment_tracking(self, shipment_id: str, tenant_id: str,
                                *, db=None) -> dict:
        params = {"tenant_id": tenant_id}
        return await self._call(
            "GET", f"/internal/orders/shipments/{shipment_id}/tracking",
            params=params)
    async def add_tracking_event(self, shipment_id: str, tenant_id: str,
                                 payload: dict, *, db=None) -> dict:
        params = {"tenant_id": tenant_id}
        return await self._call(
            "POST", f"/internal/orders/shipments/{shipment_id}/tracking",
            params=params, json=dict(payload))
    async def ship_batch(self, tenant_id: str, payload: dict, *, db=None) -> dict:
        """Create one or more carrier shipments for a fulfillment batch.

        ``payload`` accepts either one shipment-shaped object or
        ``{"shipments": [shipment, ...]}``.  The batch aggregate stays ERP-owned;
        this method only delegates the order-owned shipment facts.
        """
        entries = payload.get("shipments") if isinstance(payload, dict) else None
        if entries is None:
            entries = [payload]
        result = []
        for entry in entries:
            result.append(await self.create_shipment(tenant_id, entry, db=db))
        return {"shipments": result, "count": len(result)}

    async def fulfillment_batch_ship(self, tenant_id: str, payload: dict,
                                     *, db=None) -> dict:
        return await self.ship_batch(tenant_id, payload, db=db)

    # ---------- D1 order operations ----------
    async def split_order(self, tenant_id: str, order_id: str,
                          order_item_id: str, qty: int, *, reason: str = "",
                          actor_id: str = "", actor_kind: str = "user",
                          idempotency_key: str = "", db=None) -> dict:
        body = {"order_item_id": order_item_id, "qty": qty, "reason": reason,
                "idempotency_key": idempotency_key}
        params = {"tenant_id": tenant_id, "actor_id": actor_id,
                  "actor_kind": actor_kind or "user"}
        return await self._call("POST", f"/internal/orders/{order_id}/split",
                                params=params, json=body)
    async def merge_orders(self, tenant_id: str, order_ids: list[str], *,
                           reason: str = "", actor_id: str = "",
                           actor_kind: str = "user", idempotency_key: str = "",
                           db=None) -> dict:
        body = {"order_ids": order_ids, "reason": reason,
                "idempotency_key": idempotency_key}
        params = {"tenant_id": tenant_id, "actor_id": actor_id,
                  "actor_kind": actor_kind or "user"}
        return await self._call("POST", "/internal/orders/merge",
                                params=params, json=body)
    async def change_address(self, tenant_id: str, order_id: str,
                             address: dict, *, reason: str = "",
                             actor_id: str = "", actor_kind: str = "",
                             db=None) -> dict:
        body = {"address": address, "reason": reason}
        params = {"tenant_id": tenant_id, "actor_id": actor_id,
                  "actor_kind": actor_kind or "user"}
        return await self._call("PATCH", f"/internal/orders/{order_id}/address",
                                params=params, json=body)
    async def replace_item(self, tenant_id: str, order_id: str,
                           order_item_id: str, replacement_product_id: str,
                           *, reason: str = "", actor_id: str = "",
                           actor_kind: str = "", replacement_variant_id: str = "",
                           idempotency_key: str = "", db=None) -> dict:
        body = {"order_item_id": order_item_id,
                "replacement_product_id": replacement_product_id,
                "replacement_variant_id": replacement_variant_id,
                "reason": reason, "idempotency_key": idempotency_key}
        params = {"tenant_id": tenant_id, "actor_id": actor_id,
                  "actor_kind": actor_kind or "user"}
        return await self._call(
            "PATCH", f"/internal/orders/{order_id}/items/{order_item_id}",
            params=params, json=body)
    async def reship(self, tenant_id: str, order_id: str,
                     order_item_id: str, qty: int = 1, *, reason: str = "",
                     actor_id: str = "", actor_kind: str = "",
                     idempotency_key: str = "", db=None) -> dict:
        body = {"order_item_id": order_item_id, "qty": qty, "reason": reason,
                "idempotency_key": idempotency_key}
        params = {"tenant_id": tenant_id, "actor_id": actor_id,
                  "actor_kind": actor_kind or "user"}
        return await self._call("POST", f"/internal/orders/{order_id}/reship",
                                params=params, json=body)
    async def refund_requests(self, tenant_id: str, *, status: str = "",
                              limit: int = 100, db=None) -> dict:
        params = {"tenant_id": tenant_id, "limit": limit}
        if status:
            params["status"] = status
        return await self._call("GET", "/internal/orders/refund-requests",
                                params=params)

    async def after_sales_summary(self, tenant_id: str, *, db=None) -> dict:
        """Fetch Order-owned refund/return application status counts."""
        return await self._call(
            "GET", "/internal/orders/after-sales-summary",
            params={"tenant_id": tenant_id})

    async def return_requests(self, tenant_id: str, *, status: str = "",
                              page: int = 1, page_size: int = 50,
                              db=None) -> dict:
        params = {"tenant_id": tenant_id, "page": page, "page_size": page_size}
        if status:
            params["status"] = status
        return await self._call("GET", "/internal/orders/return-requests",
                                params=params)

    async def return_detail(self, request_id: str, tenant_id: str,
                            *, db=None) -> dict:
        return await self._call(
            "GET", f"/internal/orders/return-requests/{request_id}",
            params={"tenant_id": tenant_id})

    async def decide_return(self, request_id: str, tenant_id: str,
                            action: str, *, actor_id: str = "",
                            return_address: dict | None = None,
                            note: str = "", decision_reason: str = "",
                            operation_key: str = "", db=None) -> dict:
        if action not in {"approve", "reject"}:
            raise ValueError("unsupported return action")
        path = f"/internal/orders/return-requests/{request_id}/{action}"
        return await self._call(
            "POST", path, params={"tenant_id": tenant_id},
            headers=self._after_sales_headers(
                method="POST", path=path, tenant_id=tenant_id,
                actor_id=actor_id),
            json={"actor_id": actor_id, "return_address": return_address or {},
                  "note": note, "decision_reason": decision_reason,
                  "operation_key": operation_key})

    async def list_refunds(self, tenant_id: str, **kwargs) -> dict:
        return await self.refund_requests(tenant_id, **kwargs)

    async def refund_detail(self, request_id: str, tenant_id: str,
                            *, db=None) -> dict:
        params = {"tenant_id": tenant_id}
        return await self._call(
            "GET", f"/internal/orders/refund-requests/{request_id}",
            params=params)
    async def decide_refund(self, request_id: str, tenant_id: str,
                            status: str, *, actor_id: str = "",
                            refund_id: str = "", decision_reason: str = "",
                            operation_key: str = "", db=None) -> dict:
        body = {"status": status, "actor_id": actor_id, "refund_id": refund_id,
                "decision_reason": decision_reason,
                "operation_key": operation_key}
        params = {"tenant_id": tenant_id}
        path = f"/internal/orders/refund-requests/{request_id}/decision"
        return await self._call(
            "POST", path, params=params,
            headers=self._after_sales_headers(
                method="POST", path=path, tenant_id=tenant_id,
                actor_id=actor_id), json=body)

    async def approve_refund(self, request_id: str, tenant_id: str,
                             *, actor_id: str = "", decision_reason: str = "",
                             operation_key: str = "", db=None) -> dict:
        """Execute a provider-confirmed approval inside the Order authority."""
        params = {"tenant_id": tenant_id}
        path = f"/internal/orders/refund-requests/{request_id}/approve"
        return await self._call(
            "POST", path, params=params,
            headers=self._after_sales_headers(
                method="POST", path=path, tenant_id=tenant_id,
                actor_id=actor_id), json={"actor_id": actor_id,
                                 "decision_reason": decision_reason,
                                 "operation_key": operation_key})

    async def refund(self, request_id: str, tenant_id: str, status: str = "approved",
                     *, actor_id: str = "", refund_id: str = "",
                     decision_reason: str = "", operation_key: str = "",
                     db=None) -> dict:
        if status == "approved":
            return await self.approve_refund(
                request_id, tenant_id, actor_id=actor_id,
                decision_reason=decision_reason, operation_key=operation_key,
                db=db)
        return await self.decide_refund(request_id, tenant_id, status,
                                        actor_id=actor_id, refund_id=refund_id,
                                        decision_reason=decision_reason,
                                        operation_key=operation_key,
                                        db=db)

    async def refund_order(self, order_id: str, tenant_id: str,
                           amount_cents: int = 0, *, actor_id: str,
                           db=None) -> dict:
        body = {"amount_cents": amount_cents}
        params = {"tenant_id": tenant_id}
        path = f"/internal/orders/{order_id}/refund"
        return await self._call(
            "POST", path, params=params,
            headers=build_internal_context_headers(
                method="POST", path=path, tenant_id=tenant_id,
                operator_id=actor_id, amount_cents=amount_cents),
            json=body)
    async def coupons(self, tenant_id: str, *, active: bool | None = None,
                      limit: int = 200, db=None) -> dict:
        params: dict[str, Any] = {"tenant_id": tenant_id, "limit": limit}
        if active is not None:
            params["active"] = active
        return await self._call("GET", "/internal/orders/coupons",
                                params=params)
    async def list_coupons(self, tenant_id: str, **kwargs) -> dict:
        return await self.coupons(tenant_id, **kwargs)

    async def create_coupon(self, tenant_id: str, payload: dict, *, db=None) -> dict:
        params = {"tenant_id": tenant_id}
        return await self._call("POST", "/internal/orders/coupons",
                                params=params, json=dict(payload))
    async def update_coupon(self, coupon_id: str, tenant_id: str,
                            payload: dict, *, db=None) -> dict:
        params = {"tenant_id": tenant_id}
        return await self._call("PUT", f"/internal/orders/coupons/{coupon_id}",
                                params=params, json=dict(payload))
    async def delete_coupon(self, coupon_id: str, tenant_id: str, *, db=None) -> dict:
        params = {"tenant_id": tenant_id}
        return await self._call("DELETE", f"/internal/orders/coupons/{coupon_id}",
                                params=params)
    async def coupon_usages(self, coupon_id: str, tenant_id: str, *,
                            limit: int = 500, db=None) -> dict:
        params = {"tenant_id": tenant_id, "limit": limit}
        return await self._call(
            "GET", f"/internal/orders/coupons/{coupon_id}/usages",
            params=params)
    async def settlement_ledger(self, tenant_id: str, *, entry_type: str = "",
                                limit: int = 200, db=None) -> dict:
        params = {"tenant_id": tenant_id, "limit": limit}
        if entry_type:
            params["entry_type"] = entry_type
        return await self._call("GET", "/internal/orders/settlement/ledger",
                                params=params)
    async def settlement_summary(self, tenant_id: str, *, db=None) -> dict:
        params = {"tenant_id": tenant_id}
        return await self._call("GET", "/internal/orders/settlement/summary",
                                params=params)
    async def payouts(self, tenant_id: str, *, status: str = "",
                      limit: int = 200, db=None) -> dict:
        params = {"tenant_id": tenant_id, "limit": limit}
        if status:
            params["status"] = status
        return await self._call("GET", "/internal/orders/payouts",
                                params=params)
    async def request_payout(self, tenant_id: str, payload: dict, *, db=None) -> dict:
        params = {"tenant_id": tenant_id}
        return await self._call("POST", "/internal/orders/payouts",
                                params=params, json=dict(payload))
    async def settlement_report(self, tenant_id: str, *, period: str = "month",
                                from_date: str = "", to_date: str = "",
                                preset: str = "", currency: str = "",
                                limit: int = 0, offset: int = 0, db=None) -> dict:
        params = {"tenant_id": tenant_id, "period": period,
                  "from_date": from_date, "to_date": to_date,
                  "preset": preset, "currency": currency,
                  "limit": limit, "offset": offset}
        return await self._call("GET", "/internal/orders/settlement/report",
                                params=params)


erp_order_client = ErpOrderClient()
