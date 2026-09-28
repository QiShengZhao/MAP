import pytest
from fastapi import HTTPException

from MAPstore.core.config import settings
from MAPstore.runtime.order_promo_client import CommerceOrderPromoClient


@pytest.mark.asyncio
async def test_promo_rules_uses_commerce_order_owner_rpc(monkeypatch):
    client = CommerceOrderPromoClient()
    monkeypatch.setattr(settings, "COMMERCE_ORDER_SERVICE_URL", "http://shop-order")
    calls = []

    async def call(method, path, **kwargs):
        calls.append((method, path, kwargs))
        return {"rules": [{"id": "rule-1", "active": True}]}

    monkeypatch.setattr(client, "_call", call)
    result = await client.promo_rules("tenant-1")
    assert result == [{"id": "rule-1", "active": True}]
    assert calls == [(
        "GET", "/internal/orders/promo-rules",
        {"params": {"tenant_id": "tenant-1"}})]


@pytest.mark.asyncio
async def test_promo_rules_fails_closed_without_order_owner(monkeypatch):
    monkeypatch.setattr(settings, "COMMERCE_ORDER_SERVICE_URL", "")
    with pytest.raises(HTTPException) as error:
        await CommerceOrderPromoClient().promo_rules("tenant-1")
    assert error.value.status_code == 503
