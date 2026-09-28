"""#43：SKU 级库存台账 —— 变体独立库存/价格可查询，一规格售罄不影响其他。"""
import pytest
from sqlalchemy import select

from thor.domain.models import Tenant, User, PLATFORM_TENANT_SLUG
from MAPstore.backend.domain.catalog_models import Product, ProductVariant
from MAPstore.backend.domain.commerce_order_models import ShippingZone

ADDR = {"name": "John", "phone": "1", "country": "US", "state": "CA",
        "city": "LA", "line1": "1 Main St", "zip": "90001"}


async def _register(client, email, tenant):
    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register",
                      json={**cred, "tenant_name": tenant})
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return cred, {"Authorization": f"Bearer {tok}"}


async def _make_admin(client, db_session, email="sku-boss@x.com"):
    cred, _ = await _register(client, email, "sku-desk")
    user = await db_session.scalar(select(User).where(User.email == email))
    user.is_platform_admin = True
    await db_session.commit()
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


async def _setup(db_session):
    pt = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    if not pt:
        pt = Tenant(name="平台自营", slug=PLATFORM_TENANT_SLUG,
                    plan="enterprise")
        db_session.add(pt)
        await db_session.flush()
    zone = ShippingZone(tenant_id=pt.id, name="NA", countries=["US"],
                        base_fee_cents=500)
    p = Product(tenant_id=pt.id, name="Tee", price_cents=2000, stock=0,
                currency="USD", payment_provider="stripe", zone_id=None,
                option_names=["Size"], active=True)
    db_session.add_all([zone, p])
    await db_session.flush()
    p.zone_id = zone.id
    m = ProductVariant(tenant_id=pt.id, product_id=p.id, sku="TS-M",
                       options={"Size": "M"}, stock=0, price_cents=2000,
                       safety_stock=2)
    l = ProductVariant(tenant_id=pt.id, product_id=p.id, sku="TS-L",
                       options={"Size": "L"}, stock=5, price_cents=2200,
                       safety_stock=2)
    db_session.add_all([m, l])
    await db_session.commit()
    return pt, p, m, l


@pytest.mark.asyncio
async def test_inventory_lists_sku_rows(client, db_session):
    h = await _make_admin(client, db_session)
    await _setup(db_session)
    r = await client.get("/v1/platform/inventory", headers=h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["sku_count"] >= 2
    skus = {i["sku"]: i for i in body["items"] if i["level"] == "sku"}
    assert skus["TS-M"]["stock"] == 0 and skus["TS-M"]["low_stock"] is True
    assert skus["TS-L"]["stock"] == 5 and skus["TS-L"]["price_cents"] == 2200


@pytest.mark.asyncio
async def test_sold_out_sku_does_not_block_sibling(client, db_session,
                                                   monkeypatch):
    _, product, m, l = await _setup(db_session)

    from MAPstore.backend.platform_services import stripe_shop

    def fake_init(self, api_key="", base_url="", timeout=20.0):
        self.api_key, self.base_url, self.timeout = "sk", "https://x", timeout

    async def fake(self, order_no, currency, items, shipping_fee_cents, **kw):
        return {"id": "cs_sku", "url": "https://pay.test/sku"}

    monkeypatch.setattr(stripe_shop.StripeShopClient, "__init__", fake_init)
    monkeypatch.setattr(stripe_shop.StripeShopClient,
                        "create_checkout_session", fake)

    _, h = await _register(client, "sku-buy@x.com", "sku-buy")
    # M 已售罄
    bad = await client.post("/v1/shop/orders", headers=h, json={
        "product_id": product.id, "variant_id": m.id, "qty": 1,
        "address": ADDR})
    assert bad.status_code in (400, 409, 422), bad.text

    # L 仍可买
    ok = await client.post("/v1/shop/orders", headers=h, json={
        "product_id": product.id, "variant_id": l.id, "qty": 1,
        "address": ADDR})
    assert ok.status_code == 200, ok.text
    await db_session.refresh(l)
    await db_session.refresh(m)
    assert l.stock == 4
    assert m.stock == 0
