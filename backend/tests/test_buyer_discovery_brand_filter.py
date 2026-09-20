"""T09 buyer discovery: brand is a real Catalog filter before pagination."""
from sqlalchemy import select

from MAPstore.backend.domain.c4_product_model import ProductAttribute, ShopAttributeDef
from MAPstore.backend.domain.catalog_models import Product
from thor.domain.models import PLATFORM_TENANT_SLUG, Tenant


async def test_brand_filter_is_server_side_and_exposes_real_options(client, db_session):
    platform = await db_session.scalar(select(Tenant).where(Tenant.slug == PLATFORM_TENANT_SLUG))
    if platform is None:
        platform = Tenant(name="T09 Platform", slug=PLATFORM_TENANT_SLUG, plan="enterprise")
        db_session.add(platform)
        await db_session.flush()
    definition = ShopAttributeDef(id="t09-brand-definition", tenant_id=platform.id,
                                  category_id="t09-category", key="brand", kind="text")
    db_session.add(definition)
    for index, brand in enumerate(("Northstar", "Northstar", "Northstar", "Atlas", "Atlas")):
        product_id = f"t09-brand-product-{index}"
        db_session.add(Product(id=product_id, tenant_id=platform.id, name=f"T09 {brand} {index}",
                               slug=product_id, description="real brand fixture", price_cents=2400,
                               currency="USD", stock=8, category_id="t09-category",
                               payment_provider="stripe"))
        db_session.add(ProductAttribute(id=f"t09-brand-attribute-{index}", tenant_id=platform.id,
                                        product_id=product_id, attribute_def_id=definition.id,
                                        value_json={"value": brand}))
    await db_session.commit()

    all_rows = await client.get("/v1/shop/products", params={"shop": "platform", "page_size": 2})
    assert all_rows.status_code == 200, all_rows.text
    assert set(all_rows.json()["facets"]["brands"]) == {"Atlas", "Northstar"}

    filtered = await client.get("/v1/shop/products", params={
        "shop": "platform", "brand": "Northstar", "page": 2, "page_size": 2,
    })
    assert filtered.status_code == 200, filtered.text
    body = filtered.json()
    assert body["total"] == 3
    assert body["page"] == 2
    assert len(body["products"]) == 1
    assert all("Northstar" in product["name"] for product in body["products"])
