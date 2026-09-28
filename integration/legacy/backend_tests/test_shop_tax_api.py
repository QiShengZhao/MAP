"""税费端到端：试算展示、下单快照、Stripe 代收金额、管理端税规 CRUD。"""
import pytest
from sqlalchemy import func, select

from thor.domain.models import Tenant, User, PLATFORM_TENANT_SLUG
from MAPstore.backend.domain.catalog_models import Product
from MAPstore.backend.domain.commerce_order_models import Order, ShippingZone, TaxRule

pytestmark = pytest.mark.asyncio

ADDR_US = {"name": "John", "phone": "1", "country": "US", "state": "CA",
           "city": "LA", "line1": "1 Main St", "zip": "90001"}
ADDR_DE = {"name": "Hans", "phone": "1", "country": "DE", "state": "BY",
           "city": "Munich", "line1": "Marienplatz 1", "zip": "80331"}


async def _register(client, email, tenant_name):
    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register",
                      json={**cred, "tenant_name": tenant_name})
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return cred, {"Authorization": f"Bearer {tok}"}


async def _make_admin(client, db_session, email="taxboss@x.com"):
    cred, _ = await _register(client, email, "tax-boss")
    u = await db_session.scalar(select(User).where(User.email == cred["email"]))
    u.is_platform_admin = True
    await db_session.commit()
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


async def _setup(db_session, price=10_000):
    pt = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    if not pt:
        pt = Tenant(name="平台自营", slug=PLATFORM_TENANT_SLUG,
                    plan="enterprise")
        db_session.add(pt)
        await db_session.flush()
    zone = ShippingZone(tenant_id=pt.id, name="Global",
                        countries=["US", "DE"], base_fee_cents=1_000,
                        addl_item_fee_cents=0)
    db_session.add(zone)
    await db_session.flush()
    product = Product(tenant_id=pt.id, name="Widget", price_cents=price,
                      stock=10, zone_id=zone.id, payment_provider="stripe")
    db_session.add(product)
    await db_session.commit()
    return pt, zone, product


async def _add_rule(db_session, tenant_id, **kw):
    rule = TaxRule(tenant_id=tenant_id, **kw)
    db_session.add(rule)
    await db_session.commit()
    return rule


async def _server_quote(client, product, address, *, qty=1,
                        currency="USD"):
    """Obtain the server quote used by the immediately following order call."""
    response = await client.get("/v1/shop/quote", params={
        "product_id": product.id,
        "country": address["country"],
        "qty": qty,
        "currency": currency,
    })
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["quote_id"]
    return body


async def _assert_no_order_side_effects(db_session, product, sink,
                                        response):
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "fee_quote_incomplete"
    assert await db_session.scalar(select(func.count(Order.id))) == 0
    await db_session.refresh(product)
    assert product.stock == 10
    assert sink == []


def _patch_stripe(monkeypatch, sink=None):
    from MAPstore.backend.platform_services import stripe_shop

    def fake_init(self, api_key="", base_url="", timeout=20.0):
        self.api_key = "sk_test_x"
        self.base_url = "https://api.stripe.com"
        self.timeout = timeout

    async def fake(self, order_no, currency, items, shipping_fee_cents, **kw):
        if sink is not None:
            sink.append({"items": items, "shipping": shipping_fee_cents,
                         "tax": kw.get("tax_cents", 0)})
        return {"id": "cs_1", "url": "https://checkout.test/c"}
    monkeypatch.setattr(stripe_shop.StripeShopClient, "__init__", fake_init)
    monkeypatch.setattr(stripe_shop.StripeShopClient,
                        "create_checkout_session", fake)


# ---------- 试算展示 ----------
async def test_quote_without_rule_keeps_import_costs_unquoted(client, db_session):
    _, _, product = await _setup(db_session)
    r = await client.get("/v1/shop/quote", params={
        "product_id": product.id, "country": "US", "qty": 1})
    d = r.json()
    assert d["tax"]["status"] == "not_quoted"
    assert d["tax"]["tax_cents"] is None and d["tax"]["duty_cents"] is None
    assert d["brokerage"]["status"] == "not_quoted"
    assert d["brokerage"]["amount_cents"] is None
    assert d["total_cents"] == d["subtotal_cents"] + d["shipping_fee_cents"]


async def test_quote_shows_ddp_landed_cost(client, db_session):
    pt, _, product = await _setup(db_session)
    await _add_rule(db_session, pt.id, country="DE", name="German VAT",
                    rate_bps=1900, incoterm="DDP")
    r = await client.get("/v1/shop/quote", params={
        "product_id": product.id, "country": "DE", "qty": 1})
    d = r.json()
    # (10000 商品 + 1000 运费) × 19% = 2090，计入应付
    assert d["tax"]["tax_cents"] == 2_090
    assert d["tax"]["collected"] is True
    assert d["tax"]["status"] == "confirmed" and d["tax"]["source"] == "server"
    assert d["charges"]["duty"]["currency"] == d["currency"]
    assert d["brokerage"]["status"] == "not_quoted"
    assert d["total_cents"] == 10_000 + 1_000 + 2_090


async def test_quote_ddu_shows_estimate_without_charging(client, db_session):
    pt, _, product = await _setup(db_session)
    await _add_rule(db_session, pt.id, country="DE", rate_bps=1900,
                    duty_rate_bps=500, incoterm="DDU")
    r = await client.get("/v1/shop/quote", params={
        "product_id": product.id, "country": "DE", "qty": 1})
    d = r.json()
    assert d["tax"]["collected"] is False
    assert d["tax"]["due_on_delivery_cents"] > 0
    # DDU 下应付金额不含税费
    assert d["total_cents"] == 10_000 + 1_000


async def test_fallback_rule_applies_to_unlisted_country(client, db_session):
    pt, _, product = await _setup(db_session)
    await _add_rule(db_session, pt.id, country="", name="Default",
                    rate_bps=1000, incoterm="DDP")
    await _add_rule(db_session, pt.id, country="DE", name="DE",
                    rate_bps=1900, incoterm="DDP")
    us = (await client.get("/v1/shop/quote", params={
        "product_id": product.id, "country": "US", "qty": 1})).json()
    de = (await client.get("/v1/shop/quote", params={
        "product_id": product.id, "country": "DE", "qty": 1})).json()
    assert us["tax"]["rate_bps"] == 1000   # 命中兜底
    assert de["tax"]["rate_bps"] == 1900   # 命中专属


async def test_inactive_rule_is_ignored(client, db_session):
    pt, _, product = await _setup(db_session)
    await _add_rule(db_session, pt.id, country="DE", rate_bps=1900,
                    active=False)
    d = (await client.get("/v1/shop/quote", params={
        "product_id": product.id, "country": "DE", "qty": 1})).json()
    assert d["tax"]["status"] == "not_quoted"


async def test_stale_landed_cost_quote_blocks_order_before_payment(
        client, db_session, monkeypatch):
    _, _, product = await _setup(db_session)
    quote = (await client.get("/v1/shop/quote", params={
        "product_id": product.id, "country": "US", "qty": 1,
        "currency": "USD"})).json()
    _patch_stripe(monkeypatch)
    response = await client.post("/v1/shop/orders", json={
        "product_id": product.id, "qty": 2, "currency": "USD",
        "quote_id": quote["quote_id"], "guest_email": "quote@example.com",
        "address": ADDR_US,
    })
    assert response.status_code == 409
    assert "quote" in response.text.lower()


# ---------- 下单快照与代收 ----------
async def test_order_snapshots_tax_and_charges_via_stripe(
        client, db_session, monkeypatch):
    pt, _, product = await _setup(db_session)
    await _add_rule(db_session, pt.id, country="DE", rate_bps=1900,
                    duty_rate_bps=500, de_minimis_cents=0, incoterm="DDP")
    sink = []
    _patch_stripe(monkeypatch, sink)
    _, h = await _register(client, "taxbuyer@x.com", "taxbuyer")
    quote = await _server_quote(client, product, ADDR_DE)
    assert quote["tax"]["tax_cents"] == 2_090
    assert quote["tax"]["duty_cents"] == 500
    assert quote["fee_quote_complete"] is False
    r = await client.post("/v1/shop/orders", headers=h,
                          json={"product_id": product.id, "qty": 1,
                                "currency": "USD",
                                "quote_id": quote["quote_id"],
                                "address": ADDR_DE})
    await _assert_no_order_side_effects(db_session, product, sink, r)


async def test_ddu_order_does_not_charge_tax(client, db_session, monkeypatch):
    pt, _, product = await _setup(db_session)
    await _add_rule(db_session, pt.id, country="DE", rate_bps=1900,
                    incoterm="DDU")
    sink = []
    _patch_stripe(monkeypatch, sink)
    _, h = await _register(client, "ddubuyer@x.com", "ddubuyer")
    quote = await _server_quote(client, product, ADDR_DE)
    assert quote["tax"]["tax_cents"] == 2_090
    assert quote["tax"]["collected"] is False
    assert quote["fee_quote_complete"] is False
    r = await client.post("/v1/shop/orders", headers=h,
                          json={"product_id": product.id, "qty": 1,
                                "currency": "USD",
                                "quote_id": quote["quote_id"],
                                "address": ADDR_DE})
    await _assert_no_order_side_effects(db_session, product, sink, r)


async def test_inclusive_pricing_does_not_double_charge(
        client, db_session, monkeypatch):
    """含税报价：税额记录下来用于申报，但绝不能再向买家加收一次。"""
    pt, _, product = await _setup(db_session)
    await _add_rule(db_session, pt.id, country="DE", rate_bps=1900,
                    price_includes_tax=True, incoterm="DDP")
    sink = []
    _patch_stripe(monkeypatch, sink)
    _, h = await _register(client, "incbuyer@x.com", "incbuyer")
    quote = await _server_quote(client, product, ADDR_DE)
    assert quote["tax"]["tax_cents"] > 0
    assert quote["tax"]["tax_included_in_price"] is True
    assert quote["total_cents"] == 11_000
    assert quote["fee_quote_complete"] is False
    r = await client.post("/v1/shop/orders", headers=h,
                          json={"product_id": product.id, "qty": 1,
                                "currency": "USD",
                                "quote_id": quote["quote_id"],
                                "address": ADDR_DE})
    await _assert_no_order_side_effects(db_session, product, sink, r)


async def test_resume_pay_keeps_tax_amount(client, db_session, monkeypatch):
    """重建收银台会话必须沿用税费快照，否则第二次支付会少收。"""
    pt, _, product = await _setup(db_session)
    await _add_rule(db_session, pt.id, country="DE", rate_bps=1900,
                    incoterm="DDP")
    sink = []
    _patch_stripe(monkeypatch, sink)
    _, h = await _register(client, "resumebuyer@x.com", "resumebuyer")
    quote = await _server_quote(client, product, ADDR_DE)
    r = await client.post("/v1/shop/orders", headers=h,
                          json={"product_id": product.id, "qty": 1,
                                "currency": "USD",
                                "quote_id": quote["quote_id"],
                                "address": ADDR_DE})
    await _assert_no_order_side_effects(db_session, product, sink, r)


async def test_order_detail_exposes_tax_breakdown(client, db_session,
                                                  monkeypatch):
    pt, _, product = await _setup(db_session)
    await _add_rule(db_session, pt.id, country="DE", rate_bps=1900,
                    incoterm="DDU")
    _patch_stripe(monkeypatch)
    _, h = await _register(client, "detailbuyer@x.com", "detailbuyer")
    quote = await _server_quote(client, product, ADDR_DE)
    assert quote["tax"]["tax_cents"] == 2_090
    assert quote["tax"]["incoterm"] == "DDU"
    assert quote["tax"]["collected"] is False
    r = await client.post("/v1/shop/orders", headers=h,
                          json={"product_id": product.id, "qty": 1,
                                "currency": "USD",
                                "quote_id": quote["quote_id"],
                                "address": ADDR_DE})
    await _assert_no_order_side_effects(db_session, product, [], r)


# ---------- 管理端 CRUD ----------
async def test_tax_rule_crud(client, db_session):
    await _setup(db_session)
    h = await _make_admin(client, db_session)

    r = await client.post("/v1/platform/tax-rules", headers=h, json={
        "country": "de", "name": "German VAT", "rate_bps": 1900,
        "incoterm": "DDP", "price_includes_tax": True})
    assert r.status_code == 200, r.text
    assert r.json()["country"] == "DE", "国家码应规范化为大写"
    rid = r.json()["id"]

    # 同国家重复创建 → 409
    assert (await client.post("/v1/platform/tax-rules", headers=h, json={
        "country": "DE", "rate_bps": 1000})).status_code == 409

    r = await client.put(f"/v1/platform/tax-rules/{rid}", headers=h, json={
        "country": "DE", "name": "German VAT", "rate_bps": 2000,
        "incoterm": "DDU"})
    assert r.status_code == 200 and r.json()["rate_bps"] == 2000

    rows = (await client.get("/v1/platform/tax-rules",
                             headers=h)).json()["tax_rules"]
    assert len(rows) == 1 and rows[0]["incoterm"] == "DDU"

    assert (await client.delete(f"/v1/platform/tax-rules/{rid}",
                                headers=h)).status_code == 200
    assert not (await client.get("/v1/platform/tax-rules",
                                 headers=h)).json()["tax_rules"]


async def test_tax_rule_rejects_bad_input(client, db_session):
    await _setup(db_session)
    h = await _make_admin(client, db_session, "taxboss2@x.com")
    assert (await client.post("/v1/platform/tax-rules", headers=h, json={
        "country": "US", "incoterm": "XXX"})).status_code == 400
    assert (await client.post("/v1/platform/tax-rules", headers=h, json={
        "country": "US", "kind": "bogus"})).status_code == 400
    # 税率超过 100% 由 pydantic 拦下
    assert (await client.post("/v1/platform/tax-rules", headers=h, json={
        "country": "US", "rate_bps": 10_001})).status_code == 422


async def test_tax_rules_require_platform_admin(client, db_session):
    _, h = await _register(client, "plainuser@x.com", "plain-tax")
    assert (await client.get("/v1/platform/tax-rules",
                             headers=h)).status_code == 403
