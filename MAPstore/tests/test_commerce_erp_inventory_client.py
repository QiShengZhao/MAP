"""Order to ERP stock RPC retains a stable idempotency key and sign."""
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from MAPstore.runtime.erp_inventory_client import CommerceErpInventoryClient


@pytest.mark.asyncio
async def test_reservation_payload_is_owner_scoped_and_idempotent(monkeypatch):
    client = CommerceErpInventoryClient()
    monkeypatch.setattr(type(client), "base_url", property(lambda self: "http://erp"))
    call = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(client, "_call", call)
    await client.adjust_order_stock(
        tenant_id="t-1", order_id="o-1", operation_key="paid-1",
        lines=[{"product_id": "p-1", "variant_id": "v-1", "qty": 2}])
    call.assert_awaited_once_with("POST", "/internal/erp/inventory/adjust", json={
        "tenant_id": "t-1", "order_id": "o-1", "operation_key": "paid-1",
        "mtype": "order", "reason": "",
        "lines": [{"product_id": "p-1", "variant_id": "v-1",
                   "delta": -2, "line_ref": "o-1:paid-1:p-1:v-1:order"}],
    })


@pytest.mark.asyncio
async def test_stock_write_without_erp_url_fails_closed(monkeypatch):
    client = CommerceErpInventoryClient()
    monkeypatch.setattr(type(client), "base_url", property(lambda self: ""))
    with pytest.raises(HTTPException) as error:
        await client.adjust_order_stock(
            tenant_id="t-1", order_id="o-1",
            lines=[{"product_id": "p-1", "qty": 1}])
    assert error.value.status_code == 503
