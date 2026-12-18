"""Wishlist entries belong to the signed-in buyer, product cards stay public."""
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from MAPstore.backend.domain.catalog_models import (
    Product, ProductReview, ProductVariant, ShopWishlistItem,
)
from MAPstore.services.shop_catalog import api


@pytest.fixture
async def wishlist(monkeypatch):
    shops = [
        dict(tenant_id="home", store_slug="platform", store_name="Home", status="active"),
        dict(tenant_id="seller", store_slug="river", store_name="River", status="active",
             store_names={"fr": "Rivière"}, contact_email="private@example.test"),
        dict(tenant_id="closed", store_slug="closed", store_name="Closed", status="suspended"),
    ]
    monkeypatch.setattr(api.platform_client, "list_active_seller_shops", AsyncMock(return_value=shops))
    monkeypatch.setattr(api, "platform_tenant_id", AsyncMock(return_value="home"))
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = async_sessionmaker(engine)
    try:
        async with engine.begin() as conn:
            for model in (Product, ProductVariant, ProductReview, ShopWishlistItem):
                await conn.run_sync(model.__table__.create)
        async with sessions() as db:
            db.add_all([
                Product(id="first", tenant_id="home", slug="mug", name="Plain"),
                Product(id="second", tenant_id="seller", slug="mug", name="Blue",
                        names={"fr": "Bleu"}, descriptions={"fr": "Tasse bleue"}),
                Product(id="draft", tenant_id="seller", name="Draft", active=False),
                Product(id="suspended", tenant_id="closed", name="Suspended"),
                Product(id="orphan", tenant_id="unknown", name="Orphan"),
                ProductVariant(id="sku", product_id="second", tenant_id="seller", sku="BLUE",
                               price_cents=1400, stock=7),
                ProductVariant(id="hidden", product_id="second", tenant_id="seller", sku="OLD",
                               active=False, price_cents=1),
                ProductVariant(id="wrong", product_id="second", tenant_id="home", sku="FOREIGN",
                               price_cents=2),
                *[ProductReview(tenant_id=tenant, product_id="second", order_item_id=str(i),
                                user_id="author", order_id="order", rating=stars, status=status)
                  for i, (tenant, stars, status) in enumerate([
                      ("seller", 5, "published"), ("seller", 1, "pending"), ("home", 2, "published"),
                  ])],
                ShopWishlistItem(tenant_id="home", user_id="bob", product_id="first"),
                ShopWishlistItem(tenant_id="seller", user_id="alice", product_id="second"),
            ])
            await db.commit()

        async def get_db():
            async with sessions() as db:
                yield db

        app = FastAPI()
        app.include_router(api.router)
        app.dependency_overrides[api.get_db] = get_db
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://shop/v1/shop/") as client:
            yield app, client, shops, sessions
    finally:
        await engine.dispose()


def _sign_in(app, user_id):
    app.dependency_overrides[api.get_auth] = lambda: api.AuthContext(user_id, "buyer", "member")


async def test_guest_can_fetch_only_public_cards_by_exact_id(wishlist):
    _, client, _, _ = wishlist
    for verb, path in (("GET", "wishlist"), ("POST", "wishlist"), ("DELETE", "wishlist/first")):
        assert (await client.request(verb, path, json={"product_id": "first"})).status_code == 401
    ids = ["second", "mug", "draft", "suspended", "missing", "orphan", "first", "second"]
    response = await client.post("wishlist/products", headers={"Accept-Language": "fr-CA"},
                                 json={"product_ids": ids})
    assert response.status_code == 200
    data = response.json()
    assert set(data) == {"products"}
    assert [p["id"] for p in data["products"]] == ["second", "first"]
    blue, plain = data["products"]
    assert blue["slug"] == plain["slug"] == "mug"
    assert blue["name"] == "Bleu" and blue["description"] == "Tasse bleue"
    assert blue["seller"] == {"tenant_id": "seller", "store_slug": "river", "store_name": "Rivière"}
    assert plain["seller"]["store_slug"] == "platform"
    assert blue["rating"] == {"average": 5, "count": 1}
    assert [v["id"] for v in blue["variants"]] == ["sku"]
    assert blue["price_cents"] == 1400 and blue["stock"] == 7
    assert (await client.post("wishlist/products", json={"product_ids": []})).json() == {"products": []}
    batch = await client.post("wishlist/products", json={"product_ids": ["first"] * 100})
    assert batch.json() == {"products": [plain]}
    spoof = await client.post("wishlist/products", json={"product_ids": [], "user_id": "alice"})
    assert spoof.status_code == 422
    for invalid in (["first"] * 101, [""], ["x" * 37], ["  "], [None]):
        assert (await client.post("wishlist/products", json={"product_ids": invalid})).status_code == 422


async def test_authenticated_wishlist_is_per_buyer_across_sellers(wishlist):
    app, client, shops, sessions = wishlist
    _sign_in(app, "alice")
    for product_id in ("mug", "draft", "suspended", "orphan", "missing"):
        assert (await client.post("wishlist", json={"product_id": product_id})).status_code == 404
    for product_id in ("second", "first", "first"):
        assert (await client.post("wishlist", json={"product_id": product_id})).status_code == 200
    result = (await client.get("wishlist?lang=fr&user_id=bob")).json()
    assert result["user_id"] == "alice"
    assert result["product_ids"] == ["first", "second"]
    assert [p["name"] for p in result["products"]] == ["Plain", "Bleu"]
    assert result["products"][1]["seller"]["store_name"] == "Rivière"
    assert [p["id"] for p in (await client.get("wishlist?shop=river")).json()["products"]] == ["second"]
    shops[1]["status"] = "suspended"
    async with sessions() as db:
        (await db.get(Product, "first")).active = False
        await db.commit()
    result = (await client.get("wishlist")).json()
    assert result["product_ids"] == ["first", "second"] and result["products"] == []
    _sign_in(app, "bob")
    assert (await client.get("wishlist")).json()["product_ids"] == ["first"]
    assert (await client.delete("wishlist/second")).status_code == 200
    _sign_in(app, "alice")
    assert (await client.get("wishlist")).json()["product_ids"] == ["first", "second"]
    for product_id in ("second", "second", "first"):
        assert (await client.delete("wishlist/" + product_id)).status_code == 200
    async with sessions() as db:
        rows = (await db.scalars(select(ShopWishlistItem))).all()
        assert [(row.tenant_id, row.user_id, row.product_id) for row in rows] == [("home", "bob", "first")]


async def test_wishlist_shop_filter_prefers_slug_even_when_it_looks_like_a_tenant_id(wishlist):
    app, client, shops, _ = wishlist
    _sign_in(app, "alice")
    key = "3a8b2b6a-ab00-4045-8547-4d3f10e1d169"
    shops.insert(0, dict(tenant_id=key, store_slug="other", store_name="Other", status="active"))
    for slug in ("a" * 36, key):
        shops[2]["store_slug"] = slug
        data = (await client.get("wishlist", params={"shop": slug})).json()
        assert [p["id"] for p in data["products"]] == ["second"]
    shops[2]["store_slug"] = "river"
    assert (await client.get("wishlist", params={"shop": key})).json()["products"] == []
    assert (await client.get("wishlist?shop=self")).json()["products"] == []
    assert (await client.get("wishlist?shop=" + "b" * 36)).status_code == 404


async def test_single_shop_wishlist_preserves_other_stores_and_local_delisted_ids(wishlist):
    app, client, shops, sessions = wishlist
    # The canonical tenant owns this storefront, even if its registered slug was changed.
    shops[0]["store_slug"] = "primary"
    guest = await client.post("wishlist/products?shop=platform", json={"product_ids": ["second", "first"]})
    assert [p["id"] for p in guest.json()["products"]] == ["first"]
    _sign_in(app, "alice")
    assert (await client.post("wishlist?shop=platform", json={"product_id": "second"})).status_code == 404
    assert (await client.post("wishlist?shop=platform", json={"product_id": "first"})).status_code == 200
    for key in ("self", "platform", "primary"):
        result = (await client.get("wishlist", params={"shop": key})).json()
        assert result["product_ids"] == ["first"]
        assert [p["id"] for p in result["products"]] == ["first"]
    async with sessions() as db:
        (await db.get(Product, "first")).active = False
        await db.commit()
    result = (await client.get("wishlist?shop=platform")).json()
    assert result["product_ids"] == ["first"] and result["products"] == []
    for product_id in ("second", "first"):
        assert (await client.delete(f"wishlist/{product_id}?shop=platform")).status_code == 200
    assert (await client.get("wishlist?shop=platform")).json()["product_ids"] == []
    assert (await client.get("wishlist")).json()["product_ids"] == ["second"]
    assert (await client.get("wishlist?shop=river")).json()["product_ids"] == ["second"]
