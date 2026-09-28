"""Commerce Order client for idempotent ERP inventory movements."""
from fastapi import HTTPException

from MAPstore.runtime.service_client import CommerceServiceClient


class CommerceErpInventoryClient(CommerceServiceClient):
    url_setting = "COMMERCE_ERP_SERVICE_URL"

    async def adjust_order_stock(self, *, tenant_id: str, order_id: str,
                                 lines: list[dict], rollback: bool = False,
                                 reason: str = "", operation_key: str = "default") -> dict:
        mtype = "restock" if rollback else "order"
        payload_lines = []
        for row in lines:
            product_id = str(row.get("product_id") or "")
            variant_id = str(row.get("variant_id") or "")
            qty = int(row.get("qty") or 0)
            if not product_id or qty <= 0:
                continue
            payload_lines.append({
                "product_id": product_id, "variant_id": variant_id,
                "delta": qty if rollback else -qty,
                "line_ref": (f"{order_id}:{operation_key}:{product_id}:"
                             f"{variant_id}:{mtype}"),
            })
        if not payload_lines:
            return {"ok": True, "items": []}
        if not self.remote:
            raise HTTPException(503, "Commerce ERP inventory RPC unavailable")
        return await self._call("POST", "/internal/erp/inventory/adjust", json={
            "tenant_id": tenant_id, "order_id": order_id,
            "operation_key": operation_key, "mtype": mtype,
            "reason": reason, "lines": payload_lines})


erp_inventory_client = CommerceErpInventoryClient()
