from unittest.mock import AsyncMock

from fastapi import HTTPException
import pytest


async def test_platform_manager_cannot_become_a_storefront_operator(monkeypatch):
    from MAPstore.runtime.auth import AuthContext
    from MAPstore.services.shop_catalog import storefront_api
    monkeypatch.setattr(storefront_api.commerce_authority_client, "platform_tenant_id", AsyncMock(return_value="self-store"))
    with pytest.raises(HTTPException) as rejected:
        await storefront_api._platform_editor(AuthContext(user_id="manager", tenant_id="self-store", role="owner", is_platform_admin=True))
    assert rejected.value.status_code == 403


async def test_dedicated_self_store_operator_can_edit_canonical_storefront(monkeypatch):
    from MAPstore.runtime.auth import AuthContext
    from MAPstore.services.shop_catalog import storefront_api
    monkeypatch.setattr(storefront_api.commerce_authority_client, "platform_tenant_id", AsyncMock(return_value="self-store"))
    auth = AuthContext(user_id="self-operator", tenant_id="self-store", role="owner",
                       account_type="self_operated", store_access=True)
    assert await storefront_api._platform_editor(auth) is auth
