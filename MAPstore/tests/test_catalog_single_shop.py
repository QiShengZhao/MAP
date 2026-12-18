"""An explicit shop limits public results before ranking, projections and paging."""
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from MAPstore.backend.domain.c4_product_model import ProductAttribute, ShopAttributeDef
from MAPstore.backend.domain.catalog_models import (
    Product, ProductReview, ProductVariant, ShopBlogPost,
)
from MAPstore.backend.domain.content_product_models import ShopBlogProductLink
from MAPstore.services.shop_catalog import api, content_products_api as journal


@pytest.fixture
async def catalog(monkeypatch):
    stores = [
        dict(tenant_id="main", store_slug="primary", store_name="Home", status="active"),
        dict(tenant_id="other", store_slug="outlet", store_name="Outlet", status="active"),
    ]
    monkeypatch.setattr(api.platform_client, "list_active_seller_shops", AsyncMock(return_value=stores))
    monkeypatch.setattr(api, "platform_tenant_id", AsyncMock(return_value="main"))
    monkeypatch.setattr(journal, "resolve_shop_id", AsyncMock(return_value="main"))
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = async_sessionmaker(engine)
    try:
        async with engine.begin() as conn:
            for model in (Product, ProductVariant, ProductReview, ProductAttribute,
                          ShopAttributeDef, ShopBlogPost, ShopBlogProductLink):
                await conn.run_sync(model.__table__.create)
        async with sessions() as db:
            db.add_all([
                Product(id="dark", tenant_id="main", slug="cup", name="Coffee", price_cents=800, stock=3),
                Product(id="light", tenant_id="main", name="Milk", price_cents=700, stock=0),
                Product(id="cheap", tenant_id="other", slug="cup", name="Coffe", price_cents=1, stock=8),
                Product(id="foreign", tenant_id="other", name="Tea", currency="EUR"),
                Product(id="draft", tenant_id="main", name="Draft", active=False, currency="JPY"),
                ProductVariant(id="wrong", product_id="dark", tenant_id="other", sku="FOREIGN",
                               price_cents=1, stock=50),
                ShopBlogPost(tenant_id="main", id="post", title="Guide", slug="guide", status="published"),
            ])
            for tenant, pid in [("main", "dark"), ("other", "cheap")]:
                db.add_all([
                    ShopAttributeDef(id=tenant, tenant_id=tenant, category_id="drinks", key="brand"),
                    ProductAttribute(tenant_id=tenant, product_id=pid, attribute_def_id=tenant,
                                     value_json={"value": tenant}),
                    ShopBlogProductLink(tenant_id="main", post_id="post", product_id=pid,
                                        merchant_tenant_id=tenant),
                ])
            await db.commit()

        async def get_db():
            async with sessions() as db:
                yield db

        app = FastAPI()
        app.include_router(api.router)
        app.include_router(journal.public_router)
        app.dependency_overrides[api.get_db] = get_db
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://shop/v1/shop/") as client:
            yield client, stores
    finally:
        await engine.dispose()


async def test_store_scope_precedes_search_facets_stock_and_paging(catalog):
    client, stores = catalog
    route = "marketplace/products"
    assert (await client.get(route)).json()["total"] == 3
    for alias in ("self", "platform", "primary"):
        query = {"shop": alias, "sort": "price_asc", "page_size": 1}
        result = (await client.get(route, params=query)).json()
        assert result["total"] == 2
        assert result["currencies"] == ["USD"]
        assert result["facets"]["brands"] == ["main"]
        assert result["facets"]["attributes"] == [{"key": "brand", "label": "brand", "values": ["main"]}]
        assert [p["id"] for p in result["products"]] == ["light"]
        second = (await client.get(route, params={**query, "page": 2})).json()["products"]
        assert [p["id"] for p in second] == ["dark"]
        assert second[0]["price_cents"] == 800 and second[0]["stock"] == 3
        assert second[0]["variants"] == []
        stocked = (await client.get(route, params={**query, "in_stock": True})).json()
        assert stocked["total"] == 1 and stocked["products"] == second
    assert (await client.get(route + "?shop=platform&brand=other")).json()["total"] == 0
    assert (await client.get(route + "?shop=platform&currency=EUR")).json()["total"] == 0
    fallback = (await client.get(route + "?shop=platform&q=coffeX")).json()
    assert fallback["fallback"] and fallback["did_you_mean"] == "Coffee"
    assert [p["id"] for p in fallback["suggestions"]] == ["dark"]
    stores[0]["status"] = "suspended"
    assert (await client.get(route + "?shop=platform")).status_code == 404


async def test_journal_can_exclude_other_stores_before_resolving_prices(catalog, monkeypatch):
    client, _ = catalog
    prices = AsyncMock(return_value={"price_cents": 800, "currency": "USD"})
    monkeypatch.setattr(journal, "resolve_product_pricing", prices)
    route = "blog/guide/products?shop=platform"
    result = (await client.get(route + "&same_shop_only=true")).json()
    assert [p["id"] for p in result["products"]] == ["dark"]
    assert [call.args[1].tenant_id for call in prices.await_args_list] == ["main"]
    assert len((await client.get(route)).json()["products"]) == 2
