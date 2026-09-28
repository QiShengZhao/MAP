"""Shop/user authority is wholly Commerce-owned, including wire paths."""
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from MAPstore.core.config import settings
from MAPstore.runtime.commerce_authority_client import CommerceAuthorityClient


async def test_identity_facts_come_from_commerce_identity(monkeypatch):
    owner = AsyncMock()
    owner.platform_tenant_id.return_value = "commerce-self"
    owner.user_brief.return_value = {"id":"user", "exists":True}
    monkeypatch.setattr(CommerceAuthorityClient, "_identity", staticmethod(lambda: owner))
    client = CommerceAuthorityClient()
    assert await client.platform_tenant_id() == "commerce-self"
    assert (await client.user_brief("user"))["exists"] is True
    owner.user_brief.assert_awaited_once_with("user")


async def test_shop_reads_use_catalog_owner_not_thor(monkeypatch):
    client = CommerceAuthorityClient()
    calls = []
    async def call(method, path, **kwargs):
        calls.append((method,path,kwargs))
        return [] if path == "/internal/catalog/shops" else {"exists":False}
    monkeypatch.setattr(client, "_call", call)
    assert await client.seller_shop_by_tenant("seller") == {"exists":False}
    assert await client.seller_shop_by_slug("slug") == {"exists":False}
    assert await client.list_active_seller_shops() == []
    assert calls == [("GET","/internal/catalog/shops/by-tenant/seller",{}),
                     ("GET","/internal/catalog/shops/by-slug/slug",{}),
                     ("GET","/internal/catalog/shops",{})]


async def test_catalog_absence_never_falls_back_to_thor(monkeypatch):
    monkeypatch.setattr(settings, "COMMERCE_CATALOG_SERVICE_URL", "")
    monkeypatch.setattr(settings, "THOR_PLATFORM_SERVICE_URL", "http://thor")
    with pytest.raises(HTTPException) as error:
        await CommerceAuthorityClient().seller_shop_by_tenant("seller")
    assert error.value.status_code == 503


async def test_application_forwards_authenticated_actor(monkeypatch):
    client = CommerceAuthorityClient()
    call = AsyncMock(return_value={"status":"apply"})
    monkeypatch.setattr(client,"_call",call)
    await client.apply_seller_shop(tenant_id="seller",actor_id="operator",store_name="Seller",store_slug="seller")
    body = call.await_args.kwargs["json"]
    assert body["actor_id"] == "operator" and body["tenant_id"] == "seller"
    assert "status" not in body and "commission_rate_bps" not in body
