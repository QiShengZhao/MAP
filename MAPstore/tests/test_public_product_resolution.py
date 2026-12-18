"""The URL token belongs to the requested shop, even when it is another shop's ID."""
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from MAPstore.backend.domain.c6_ugc_models import ProductAnswer, ProductQuestion
from MAPstore.backend.domain.catalog_models import Product, ProductReview, ProductVariant
from MAPstore.runtime.auth import AuthContext, get_auth
from MAPstore.runtime.erp_storefront_client import commerce_erp_storefront_client
from MAPstore.services.shop_catalog import api, product_model, ugc_api


@pytest.fixture
async def catalog(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        for model in (Product, ProductVariant, ProductReview, ProductQuestion, ProductAnswer):
            await conn.run_sync(model.__table__.create)

    async def resolve_shop(db, shop):
        return {"self-01": "a", "self-02": "b"}[shop]

    for routes in (api, ugc_api):
        monkeypatch.setattr(routes, "resolve_shop_id", resolve_shop)
    monkeypatch.setattr(api.order_client, "market_zone", AsyncMock(return_value=None))
    monkeypatch.setattr(product_model, "get_product_model", AsyncMock(return_value={}))
    monkeypatch.setattr(commerce_erp_storefront_client, "product_images", AsyncMock(return_value=[]))
    app = FastAPI()
    app.include_router(api.router)
    app.include_router(ugc_api.public_router)
    app.dependency_overrides[get_auth] = lambda: AuthContext("buyer", "buyer-tenant", "buyer")
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            app.dependency_overrides[api.get_db] = lambda: db
            app.dependency_overrides[ugc_api.get_db_catalog] = lambda: db
            db.add_all([
                Product(tenant_id="a", id="qa-electronics", slug="qa-electronics", name="A"),
                Product(tenant_id="a", id="a-only", name="A only"),
                Product(tenant_id="b", id="qa-market-b", slug="qa-electronics", name="B"),
                Product(tenant_id="b", id="b-id", slug="b-id-slug", name="B by ID"),
                Product(tenant_id="b", slug="b-id", name="B by slug"),
                Product(tenant_id="b", id="hidden", name="Inactive", active=False),
                Product(tenant_id="b", slug="hidden", name="Slug shadowing inactive ID"),
                Product(tenant_id="b", slug="inactive-slug", name="Inactive slug", active=False),
            ])
            for tenant, product in [("a", "qa-electronics"), ("b", "qa-market-b")]:
                db.add(ProductReview(tenant_id=tenant, product_id=product, status="published",
                                     user_id="buyer", order_id=tenant, order_item_id=tenant, body=tenant))
                db.add(ProductQuestion(tenant_id=tenant, product_id=product, status="published",
                                       user_id="buyer", question=tenant))
            await db.commit()
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                yield client, db
    finally:
        await engine.dispose()


async def test_shared_slug_does_not_resolve_foreign_id(catalog):
    client, _ = catalog
    for shop, expected in [("self-01", "qa-electronics"), ("self-02", "qa-market-b")]:
        result = await client.get("/v1/shop/products/qa-electronics", params={"shop": shop})
        assert result.status_code == 200
        assert result.json()["id"] == expected
        assert result.json()["rating"]["count"] == 1


async def test_reviews_and_questions_use_resolved_product(catalog):
    client, db = catalog
    # An inconsistent foreign row must not be visible even if it points at B's ID.
    db.add(ProductReview(tenant_id="a", product_id="qa-market-b", status="published",
                         user_id="buyer", order_id="other", order_item_id="other", body="foreign"))
    await db.commit()
    reviews = await client.get("/v1/shop/products/qa-electronics/reviews?shop=self-02")
    assert reviews.status_code == 200
    assert reviews.json()["summary"]["count"] == 1
    assert [r["body"] for r in reviews.json()["reviews"]] == ["b"]
    qa = await client.get("/v1/shop/ugc/products/qa-electronics/qa?shop=self-02")
    assert qa.status_code == 200
    assert [q["question"] for q in qa.json()["questions"]] == ["b"]


async def test_question_written_to_resolved_id_in_selected_shop(catalog):
    client, db = catalog
    result = await client.post("/v1/shop/ugc/questions", json={
        "shop": "self-02", "product_id": "qa-electronics", "question": "Does it fit?",
    })
    assert result.status_code == 200
    question = await db.get(ProductQuestion, result.json()["id"])
    assert (question.tenant_id, question.product_id, question.status) == ("b", "qa-market-b", "pending")


async def test_local_id_has_priority_over_local_slug(catalog):
    client, _ = catalog
    response = await client.get("/v1/shop/products/b-id?shop=self-02")
    assert response.status_code == 200
    assert response.json()["id"] == "b-id"


@pytest.mark.parametrize("token", ["a-only", "hidden", "inactive-slug"])
async def test_foreign_and_unpublished_products_are_not_accessible(catalog, token):
    client, _ = catalog
    for path in (f"products/{token}", f"products/{token}/reviews", f"ugc/products/{token}/qa"):
        response = await client.get(f"/v1/shop/{path}", params={"shop": "self-02"})
        assert response.status_code == 404, path
    posted = await client.post("/v1/shop/ugc/questions", json={
        "shop": "self-02", "product_id": token, "question": "Does it fit?",
    })
    assert posted.status_code == 404
