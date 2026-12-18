from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from MAPstore.services import shop_common


UUID = "d7e8931e-80aa-44ec-b947-fa08e31bdb9d"


@pytest.mark.parametrize("slug,found,status,expected", [
    ("s" * 36, True, "active", "seller"),
    ("s" * 36, False, "", None),
    (UUID, True, "active", "seller"),
    (UUID, True, "suspended", None),
    (UUID, False, "", UUID),
])
async def test_resolve_public_seller_before_legacy_tenant_id(monkeypatch, slug, found, status, expected):
    async def uncached(key, loader):
        return await loader()

    by_slug = AsyncMock(return_value={"exists": found, "tenant_id": "seller", "status": status})
    by_id = AsyncMock(return_value={"exists": True, "tenant_id": UUID, "status": "active"})
    bind = AsyncMock()
    monkeypatch.setattr(shop_common, "_cached_id", uncached)
    monkeypatch.setattr(shop_common, "set_tenant_context", bind)
    monkeypatch.setattr(shop_common.platform_client, "seller_shop_by_slug", by_slug)
    monkeypatch.setattr(shop_common.platform_client, "seller_shop_by_tenant", by_id)
    db = object()
    if expected:
        assert await shop_common.resolve_shop_id(db, slug) == expected
        bind.assert_awaited_once_with(db, expected)
    else:
        with pytest.raises(HTTPException) as exc:
            await shop_common.resolve_shop_id(db, slug)
        assert exc.value.status_code == 404
        bind.assert_not_awaited()
    by_slug.assert_awaited_once_with(slug, db=db)
    if expected == UUID:
        by_id.assert_awaited_once_with(UUID, db=db)
    else:
        by_id.assert_not_awaited()
