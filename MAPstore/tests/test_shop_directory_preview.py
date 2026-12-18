"""Buyer directory previews are optional and isolated to each visible store."""
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from MAPstore.backend.domain.catalog_models import Product, ShopCategory
from MAPstore.services.shop_catalog import api


@pytest.mark.parametrize("kind, identity", [
    ("self_operated", {"is_self_operated": True, "brand_name": "Hearth & Form"}),
    ("merchant", {"is_self_operated": False}),
    ("unknown", {}),
    (None, {}),
])
def test_public_identity_only_comes_from_seller_authority(kind, identity):
    store = dict(id="1", tenant_id="tenant", store_slug="platform", store_name="Hearth & Form",
                 store_names={"fr": "Maison", "de": "Zuhause"}, store_logo="/logo.png",
                 description="Home", commission_rate_bps=0, contact_email="private@example.test",
                 is_self_operated=True, brand_name="Daymark", brand_key="21")
    if kind is not None:
        store["commerce_kind"] = kind
    assert api._public_shop(store, "fr") == {
        "id": "1", "tenant_id": "tenant", "store_slug": "platform", "store_name": "Maison",
        "store_logo": "/logo.png", "description": "Home", "product_count": 0, **identity,
    }


async def test_directory_and_detail_localize_without_losing_source_name(monkeypatch):
    store = dict(id="1", tenant_id="tenant", store_slug="river-shop", store_name="Field Carry",
                 store_names={"zh-CN": "野外行囊", "fr": "En voyage"}, commerce_kind="self_operated",
                 status="active", exists=True)
    stores = [store, dict(store, tenant_id="hidden", store_slug="hidden", status="suspended")]
    monkeypatch.setattr(api.platform_client, "list_active_seller_shops", AsyncMock(return_value=stores))
    monkeypatch.setattr(api.platform_client, "seller_shop_by_slug", AsyncMock(return_value=store))
    bind = AsyncMock()
    monkeypatch.setattr(api, "set_tenant_context", bind)
    db = AsyncMock()
    db.scalar.return_value = 3
    for lang, query, localized in [
        ("zh-CN", "  fIeLd  ", "野外行囊"),
        ("zh-CN", "行囊", "野外行囊"),
        ("fr", "FIELD", "En voyage"),
        ("fr", "RIVER-", "En voyage"),
        ("fr", "voyage river-shop", "En voyage"),
        ("fr", "Field Carry river-shop", "En voyage"),
        ("it", "Carry", "Field Carry"),
    ]:
        result = await api.list_shops(q=query, lang=lang, page=1, page_size=4, db=db)
        assert result["total"] == 1
        detail = await api.shop_detail("river-shop", lang=lang, db=db)
        assert result["shops"] == [detail["shop"]]
        shop = detail["shop"]
        assert shop["is_self_operated"] is True
        assert shop["brand_name"] == "Field Carry"
        assert shop["store_name"] == localized
        assert shop["product_count"] == 3
        assert "store_names" not in shop
    assert store["store_name"] == "Field Carry"
    assert "product_count" not in store
    assert all(call.args[1] == "tenant" for call in bind.await_args_list)


async def test_directory_matches_source_name_without_exposing_merchant_metadata(monkeypatch):
    store = dict(id="2", tenant_id="merchant", store_slug="self-01", store_name="Straße",
                 store_names={"fr": "La rue"}, commerce_kind="merchant", status="active",
                 contact_email="private@example.test")
    monkeypatch.setattr(api.platform_client, "list_active_seller_shops", AsyncMock(return_value=[store]))
    monkeypatch.setattr(api, "set_tenant_context", AsyncMock())
    db = AsyncMock()
    db.scalar.return_value = 0
    result = await api.list_shops(q="STRASSE", lang="fr", page=1, page_size=4, db=db)
    assert result["shops"] == [{
        "id": "2", "tenant_id": "merchant", "store_slug": "self-01", "store_name": "La rue",
        "store_logo": "", "description": "", "product_count": 0, "is_self_operated": False,
    }]


async def test_directory_preview_preserves_counts_visibility_and_tenant_boundaries(monkeypatch):
    stores = [
        dict(id=tid, tenant_id=tid, store_slug=tid, store_name=tid,
             status="suspended" if tid == "closed" else "active",
             contact_email="private@example.test")
        for tid in ("a", "b", "c", "closed", "empty", "next")
    ]
    monkeypatch.setattr(api.platform_client, "list_active_seller_shops", AsyncMock(return_value=stores))
    bind = AsyncMock()
    monkeypatch.setattr(api, "set_tenant_context", bind)

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Product.__table__.create)
            await connection.run_sync(ShopCategory.__table__.create)
        async with async_sessionmaker(engine)() as db:
            db.add_all([
                ShopCategory(tenant_id="a", id="books", slug="books", name="Books", names={"zh-CN": "图书"}),
                ShopCategory(tenant_id="a", id="toys", slug="toys", name="Toys"),
                ShopCategory(tenant_id="c", id="old", slug="old", name="Private", active=False),
                Product(tenant_id="a", name="One", category_id="books"),
                Product(tenant_id="a", name="Two", category_id="books", names={"zh-CN": "第二册"}, image_url="/two.png"),
                Product(tenant_id="a", name="Puzzle", category_id="toys", image_url="/other.png"),
                Product(tenant_id="a", name="Draft", category_id="toys", active=False),
                Product(tenant_id="a", name="Unassigned"),
                Product(tenant_id="b", name="Foreign category", category_id="books"),
                Product(tenant_id="c", name="Inactive category", category_id="old"),
                Product(tenant_id="empty", name="Hidden", active=False),
            ])
            await db.commit()
            queries = []
            event.listen(engine.sync_engine, "before_cursor_execute",
                         lambda *args: queries.append(args[2]))
            params = dict(q="", page=1, page_size=4, lang="zh-CN", db=db)
            result = await api.list_shops(**params, include_preview=True)
            assert len(queries) == 4
            assert [call.args[1] for call in bind.await_args_list] == ["a", "b", "c", "empty"]
            assert result["total"] == 5
            a, b, c, empty = result["shops"]
            assert a["preview"] == {"category": "图书", "name": "第二册", "image_url": "/two.png"}
            assert b["preview"] == {"category": "", "name": "Foreign category", "image_url": ""}
            assert c["preview"]["category"] == ""
            assert "preview" not in empty
            assert "contact_email" not in a
            assert [shop["product_count"] for shop in result["shops"]] == [4, 1, 1, 0]
            default = await api.list_shops(**params)
            assert default["shops"] == [
                {k: v for k, v in shop.items() if k != "preview"} for shop in result["shops"]
            ]
            assert all("preview" not in shop for shop in stores)
    finally:
        await engine.dispose()
