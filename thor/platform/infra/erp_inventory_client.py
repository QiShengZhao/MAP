"""Value-DTO client for ERP-owned inventory adjustments."""
from __future__ import annotations

from thor.platform.infra.service_client import ServiceClient


class ErpInventoryClient(ServiceClient):
    url_setting = "ERP_SERVICE_URL"

    async def adjust_order_stock(self, *, tenant_id: str, order_id: str,
                                 lines: list[dict], rollback: bool = False,
                                 reason: str = "", operation_key: str = "default") -> dict:
        """Reserve/release ERP inventory through the internal RPC.

        The order DB session is intentionally not accepted here.  Every mode
        uses HTTP, preventing accidental cross-domain writes when callers hold
        an ORDER session.
        """
        mtype = "restock" if rollback else "order"
        payload_lines = []
        for row in lines:
            product_id = str(row.get("product_id") or "")
            variant_id = str(row.get("variant_id") or "")
            qty = int(row.get("qty") or 0)
            if not product_id or qty <= 0:
                continue
            payload_lines.append({
                "product_id": product_id,
                "variant_id": variant_id,
                "delta": qty if rollback else -qty,
                "line_ref": (f"{order_id}:{operation_key}:{product_id}:"
                             f"{variant_id}:{mtype}"),
            })
        if not payload_lines:
            return {"ok": True, "items": []}
        payload = {"tenant_id": tenant_id, "order_id": order_id,
                   "operation_key": operation_key,
                   "mtype": mtype, "reason": reason,
                   "lines": payload_lines}
        if not self.remote:
            # Order is a separate process even in development.  Never import
            # the ERP router or open its database as a compatibility fallback.
            from fastapi import HTTPException
            raise HTTPException(503, "ERP inventory RPC unavailable")
        return await self._call("POST", "/internal/erp/inventory/adjust",
                                json=payload)


erp_inventory_client = ErpInventoryClient()
