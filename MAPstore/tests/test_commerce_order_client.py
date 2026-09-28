"""The Commerce Order DTO client never reaches into a foreign ORM/session."""
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from MAPstore.runtime.order_client import CommerceOrderClient


@pytest.mark.asyncio
async def test_order_owner_client_fails_closed_without_url(monkeypatch):
    client = CommerceOrderClient()
    monkeypatch.setattr(type(client), "base_url", property(lambda self: ""))
    with pytest.raises(HTTPException) as error:
        await client.order_brief("o-1", db=object())
    assert error.value.status_code == 503


@pytest.mark.asyncio
async def test_order_owner_client_keeps_tenant_scoped_support_contract(monkeypatch):
    client = CommerceOrderClient()
    monkeypatch.setattr(type(client), "base_url", property(lambda self: "http://order"))
    call = AsyncMock(return_value={"id": "o-1", "tenant_id": "t-1"})
    monkeypatch.setattr(client, "_call", call)
    result = await client.order_brief_for_user("o-1", "t-1", "u-1", db=object())
    assert result["id"] == "o-1"
    call.assert_awaited_once_with(
        "GET", "/internal/orders/o-1/brief",
        params={"tenant_id": "t-1", "user_id": "u-1"})


@pytest.mark.asyncio
async def test_order_owner_client_requires_rpc_for_delete_guard(monkeypatch):
    client = CommerceOrderClient()
    monkeypatch.setattr(type(client), "base_url", property(lambda self: "http://order"))
    call = AsyncMock(return_value={"has_open_orders": True})
    monkeypatch.setattr(client, "_call", call)
    assert await client.product_has_open_orders("p-1") is True
    call.assert_awaited_once_with(
        "GET", "/internal/orders/products/p-1/open-orders")


@pytest.mark.asyncio
async def test_order_owner_client_preserves_promo_write_payload(monkeypatch):
    client = CommerceOrderClient()
    monkeypatch.setattr(type(client), "base_url", property(lambda self: "http://order"))
    call = AsyncMock(return_value={"id": "rule-1"})
    monkeypatch.setattr(client, "_call", call)
    result = await client.update_promo_rule("rule-1", {"tenant_id": "t-1"}, db=object())
    assert result["id"] == "rule-1"
    call.assert_awaited_once_with(
        "PUT", "/internal/orders/promo-rules/rule-1",
        json={"tenant_id": "t-1"})
