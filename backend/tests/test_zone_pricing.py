"""#27：按 zone / 国家返回多币种折算价。"""
import pytest
from sqlalchemy import select

from thor.domain.models import Tenant, PLATFORM_TENANT_SLUG
from MAPstore.backend.domain.catalog_models import FxRate, Product, ProductZonePrice
from MAPstore.backend.domain.commerce_order_models import ShippingZone


async def _register(client, email, tenant_name):
    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register",
                      json={**cred, "tenant_name": tenant_name})
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return cred, {"Authorization": f"Bearer {tok}"}


async def _make_admin(client, db_session, email="zone-boss@x.com"):
    cred, _ = await _register(client, email, "zone-desk")
    from thor.domain.models import User
    user = await db_session.scalar(select(User).where(User.email == email))
    user.is_platform_admin = True
    await db_session.commit()
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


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
async def test_same_sku_different_zone_currency(client, db_session):
    h = await _make_admin(client, db_session)
    pt = await _ensure_platform(db_session)

    eu = ShippingZone(tenant_id=pt.id, name="EU", countries=["DE", "FR"],
                      base_fee_cents=800, currency="EUR", warehouse="DE-FRA")
    us = ShippingZone(tenant_id=pt.id, name="NA", countries=["US", "CA"],
                      base_fee_cents=500, currency="USD", warehouse="US-LAX")
    db_session.add_all([eu, us])
    await db_session.flush()

    p = Product(tenant_id=pt.id, name="Zone Mug", price_cents=1080,
                currency="USD", stock=20, active=True)
    db_session.add(p)
    await db_session.flush()

    # 显式欧盟价：10.00 EUR；北美走 USD 主档
    db_session.add(ProductZonePrice(
        product_id=p.id, zone_id=eu.id, price_cents=1000, currency="EUR"))
    db_session.add(FxRate(currency="EUR", rate_to_usd=1.08, source="test"))
    await db_session.commit()

    de = await client.get(f"/v1/shop/products/{p.id}?country=DE")
    assert de.status_code == 200, de.text
    body_de = de.json()
    assert body_de["currency"] == "EUR"
    assert body_de["price_cents"] == 1000
    assert body_de["zone_id"] == eu.id
    assert body_de["pricing_source"] == "zone_price"

    us_r = await client.get(f"/v1/shop/products/{p.id}?country=US")
    assert us_r.status_code == 200
    body_us = us_r.json()
    assert body_us["currency"] == "USD"
    assert body_us["price_cents"] == 1080
    assert body_us["zone_id"] == us.id


@pytest.mark.asyncio
async def test_fx_fallback_when_no_zone_price(client, db_session):
    h = await _make_admin(client, db_session, "zone-fx@x.com")
    pt = await _ensure_platform(db_session)
    jp = ShippingZone(tenant_id=pt.id, name="JP", countries=["JP"],
                      base_fee_cents=900, currency="JPY", warehouse="JP-TYO")
    db_session.add(jp)
    await db_session.flush()
    p = Product(tenant_id=pt.id, name="FX Mug", price_cents=1340,
                currency="USD", stock=5, active=True)
    db_session.add(p)
    # 1 JPY = 0.0067 USD → 1340 USD cents / 0.0067 ≈ 200000 JPY cents
    db_session.add(FxRate(currency="JPY", rate_to_usd=0.0067, source="test"))
    await db_session.commit()

    r = await client.get(f"/v1/shop/products/{p.id}?zone_id={jp.id}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["currency"] == "JPY"
    assert body["pricing_source"] == "fx"
    assert body["price_cents"] == max(1, int(round(1340 / 0.0067)))


@pytest.mark.asyncio
async def test_admin_set_zone_price(client, db_session):
    h = await _make_admin(client, db_session, "zone-admin@x.com")
    pt = await _ensure_platform(db_session)
    z = ShippingZone(tenant_id=pt.id, name="UK", countries=["GB"],
                     currency="GBP", warehouse="UK-LON")
    p = Product(tenant_id=pt.id, name="Admin Mug", price_cents=2000,
                currency="USD", stock=3, active=True)
    db_session.add_all([z, p])
    await db_session.commit()

    r = await client.put(
        f"/v1/platform/products/{p.id}/zone-prices/{z.id}",
        headers=h, json={"price_cents": 1599, "currency": "GBP"})
    assert r.status_code == 200, r.text
    assert r.json()["price_cents"] == 1599

    listed = await client.get(
        f"/v1/platform/products/{p.id}/zone-prices", headers=h)
    assert listed.status_code == 200
    assert len(listed.json()["prices"]) == 1
