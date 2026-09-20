"""#31：运费按 zone / 重量差异化，不再单一模板。"""
import pytest
from sqlalchemy import select

from thor.domain.models import Tenant, PLATFORM_TENANT_SLUG
from MAPstore.backend.domain.catalog_models import Product
from MAPstore.backend.domain.commerce_order_models import ShippingZone


async def _ensure_platform(db_session):
    pt = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    if not pt:
        pt = Tenant(name="平台自营", slug=PLATFORM_TENANT_SLUG,
                    plan="enterprise")
        db_session.add(pt)
        await db_session.commit()
    return pt


@pytest.mark.asyncio
async def test_quote_differs_by_zone_and_weight(client, db_session):
    pt = await _ensure_platform(db_session)
    us = ShippingZone(
        tenant_id=pt.id, name="NA", countries=["US"],
        base_fee_cents=500, addl_item_fee_cents=100,
        per_kg_fee_cents=0, free_weight_g=0, currency="USD")
    eu = ShippingZone(
        tenant_id=pt.id, name="EU", countries=["DE"],
        base_fee_cents=900, addl_item_fee_cents=200,
        per_kg_fee_cents=400, free_weight_g=500, currency="EUR")
    db_session.add_all([us, eu])
    await db_session.flush()
    light = Product(tenant_id=pt.id, name="Light", price_cents=1000,
                    currency="USD", stock=10, weight_g=200, active=True)
    heavy = Product(tenant_id=pt.id, name="Heavy", price_cents=1000,
                    currency="USD", stock=10, weight_g=2500, active=True)
    db_session.add_all([light, heavy])
    await db_session.commit()

    q_us = (await client.get("/v1/shop/quote", params={
        "product_id": light.id, "country": "US", "qty": 1})).json()
    q_eu_light = (await client.get("/v1/shop/quote", params={
        "product_id": light.id, "country": "DE", "qty": 1})).json()
    q_eu_heavy = (await client.get("/v1/shop/quote", params={
        "product_id": heavy.id, "country": "DE", "qty": 1})).json()

    assert q_us["shipping_fee_cents"] == 500
    assert q_eu_light["shipping_fee_cents"] == 900
    # 2500g - 500 free = 2000g → +800 cents @ 400/kg
    assert q_eu_heavy["shipping_fee_cents"] == 900 + 800
    assert q_us["shipping_fee_cents"] != q_eu_light["shipping_fee_cents"]
    assert q_eu_light["shipping_fee_cents"] != q_eu_heavy["shipping_fee_cents"]
    assert q_us["zone"] == "NA" and q_eu_heavy["zone"] == "EU"
