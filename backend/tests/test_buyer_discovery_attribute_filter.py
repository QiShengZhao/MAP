"""T09 buyer discovery: real Catalog attributes filter before pagination."""
from sqlalchemy import select

from MAPstore.backend.domain.c4_product_model import ProductAttribute, ShopAttributeDef
from MAPstore.backend.domain.catalog_models import Product
from thor.domain.models import PLATFORM_TENANT_SLUG, Tenant


async def test_attribute_key_filter_is_server_side_and_exposes_real_options(client, db_session):
    platform = await db_session.scalar(select(Tenant).where(Tenant.slug == PLATFORM_TENANT_SLUG))
    if platform is None:
        platform = Tenant(name="T09 Platform", slug=PLATFORM_TENANT_SLUG, plan="enterprise")
        db_session.add(platform)
        await db_session.flush()
    definition = ShopAttributeDef(id="t09-attribute_key-definition", tenant_id=platform.id,
                                  category_id="t09-category", key="voltage", kind="text")
    db_session.add(definition)
    for index, attribute_key in enumerate(("110V", "110V", "110V", "Atlas", "Atlas")):
        product_id = f"t09-attribute_key-product-{index}"
        db_session.add(Product(id=product_id, tenant_id=platform.id, name=f"T09 {attribute_key} {index}",
                               slug=product_id, description="real attribute_key fixture", price_cents=2400,
                               currency="USD", stock=8, category_id="t09-category",
                               payment_provider="stripe"))
        db_session.add(ProductAttribute(id=f"t09-attribute_key-attribute-{index}", tenant_id=platform.id,
                                        product_id=product_id, attribute_def_id=definition.id,
                                        value_json={"value": attribute_key}))
    await db_session.commit()

    all_rows = await client.get("/v1/shop/products", params={"shop": "platform", "page_size": 2})
    assert all_rows.status_code == 200, all_rows.text
    attributes = all_rows.json()["facets"]["attributes"]
    voltage = next(item for item in attributes if item["key"] == "voltage")
    assert set(voltage["values"]) == {"Atlas", "110V"}

    filtered = await client.get("/v1/shop/products", params={
        "shop": "platform", "attribute_key": "voltage", "attribute_value": "110V",
        "page": 2, "page_size": 2,
    })
    assert filtered.status_code == 200, filtered.text
    body = filtered.json()
    assert body["total"] == 3
    assert body["page"] == 2
    assert len(body["products"]) == 1
    assert all("110V" in product["name"] for product in body["products"])
