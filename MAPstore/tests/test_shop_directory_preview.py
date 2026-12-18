"""Buyer directory previews are optional and isolated to each visible store."""
from unittest.mock import AsyncMock

from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from MAPstore.backend.domain.catalog_models import Product, ShopCategory
from MAPstore.services.shop_catalog import api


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
