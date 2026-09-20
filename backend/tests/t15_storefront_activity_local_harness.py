"""Self-contained real-service fixture for T15 storefront activity acceptance.

This imports the existing isolated storefront mesh and replaces only its seed
function.  The records are real Catalog/Order/ERP rows; this is not a browser
mock and does not replace any HTTP response.
"""
from datetime import datetime, timedelta

import shopfront_collection_local_harness as base
from MAPstore.backend.domain.catalog_models import Product, ShopCategory


async def _seed(client, factory) -> None:
    tenant_a, headers_a = await base._account(
        client, factory, suffix="a", slug="activity-shop-a")
    tenant_b, headers_b = await base._account(
        client, factory, suffix="b", slug="activity-shop-b")
    async with factory() as db:
        category = ShopCategory(tenant_id=tenant_a, name="Launch category",
                                slug="launch-category", active=True)
        db.add(category)
        await db.flush()
        launch = Product(tenant_id=tenant_a, name="Real launch product",
                         price_cents=2500, stock=12, currency="USD",
                         active=True, category_id=category.id,
                         tags=["launch-collection"])
        other = Product(tenant_id=tenant_a, name="Real other product",
                        price_cents=3100, stock=12, currency="USD",
                        active=True, category_id=category.id, tags=["other"])
        foreign = Product(tenant_id=tenant_b, name="Foreign product",
                          price_cents=4500, stock=12, currency="USD",
                          active=True, tags=["launch-collection"])
        db.add_all([launch, other, foreign])
        await db.commit()

    await base._publish_collection(client, headers_a, code="activity-a",
                                   slug="activity-shop-a", modules=[{
        "id": "launch-grid", "type": "grid", "config": {
            "title": "Launch collection", "collection_handle": "launch-collection",
            "activity_handle": "launch-collection",
        }, "visibility": {"enabled": True, "countries": []},
    }])
    await base._publish_collection(client, headers_b, code="activity-b",
                                   slug="activity-shop-b", modules=[{
        "id": "foreign-grid", "type": "grid", "config": {
            "title": "Foreign collection", "collection_handle": "launch-collection",
            "activity_handle": "launch-collection",
        }, "visibility": {"enabled": True, "countries": []},
    }])

    now = datetime.utcnow()
    common = {
        "kind": "flash", "discount_payload": {"off_percent": 15},
        "collection_handle": "launch-collection", "market_countries": ["US"],
        "requires_login": False, "member_tiers": [],
        "starts_at": (now - timedelta(minutes=5)).isoformat(),
        "ends_at": (now + timedelta(hours=2)).isoformat(),
        "active": True,
    }
    for name, start, end in [
        ("Live launch", now - timedelta(minutes=5), now + timedelta(hours=2)),
        ("Future launch", now + timedelta(hours=2), now + timedelta(hours=3)),
        ("Expired launch", now - timedelta(hours=3), now - timedelta(hours=2)),
    ]:
        body = {**common, "name": name, "starts_at": start.isoformat(),
                "ends_at": end.isoformat()}
        response = await client.post("/v1/erp/shop/promo-rules/activities",
                                     headers=headers_a, json=body)
        if response.is_error:
            raise RuntimeError(f"activity seed failed: {response.status_code} {response.text}")
    for slug in ("activity-shop-a", "activity-shop-b"):
        shop = await client.get(f"/v1/shop/shops/{slug}")
        if shop.is_error:
            raise RuntimeError(f"shop fixture failed: {slug} {shop.status_code} {shop.text}")


base._seed = _seed


if __name__ == "__main__":
    import asyncio
    asyncio.run(base.main())
