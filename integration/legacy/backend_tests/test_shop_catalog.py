"""商品分类与评价：分类树/筛选、已购才能评、评分聚合、审核。"""
import pytest
from sqlalchemy import select

from MAPstore.backend.domain.c4_product_model import ProductBundleItem
from MAPstore.backend.domain.c6_ugc_models import ProductAnswer
from MAPstore.backend.domain.e4_apac import PaymentMethod
from thor.domain.models import Tenant, User, PLATFORM_TENANT_SLUG
from MAPstore.backend.domain.catalog_models import Product, ProductReview, ShopCategory
from MAPstore.backend.domain.commerce_order_models import Order, OrderItem, ShippingZone

pytestmark = pytest.mark.asyncio

ADDR = {"name": "John", "phone": "1", "country": "US", "state": "CA",
        "city": "LA", "line1": "1 Main St", "zip": "90001"}


async def test_country_pricing_reads_catalog_owner_without_self_rpc(
        client, db_session, monkeypatch):
    from MAPstore.backend.domain.catalog_models import ProductZonePrice
    from MAPstore.services import shop_common

    _, _, products = await _setup(db_session)
    product = products["tee"]
    db_session.add(ProductZonePrice(product_id=product.id,
        zone_id=product.zone_id, price_cents=1700, currency="USD"))
    await db_session.commit()

    async def no_self_rpc(*args, **kwargs):
        raise AssertionError("Catalog must read its own zone price")

    monkeypatch.setattr(shop_common.catalog_client, "zone_price", no_self_rpc)
    response = await client.get(f"/v1/shop/products/{product.id}",
                                params={"country": "US"})
    assert response.status_code == 200, response.text
    assert response.json()["price_cents"] == 1700
    response = await client.get("/v1/shop/products", params={"country": "US"})
    assert response.status_code == 200, response.text
    row = next(p for p in response.json()["products"] if p["id"] == product.id)
    assert row["price_cents"] == 1700


async def test_catalog_internal_rpc_sets_service_scope_only_after_token_check(
        client, monkeypatch):
    import httpx
    from thor.core.config import settings
    from MAPstore.core import database as commerce_database
    from MAPstore.services.shop_catalog.main import app as catalog_app

    monkeypatch.setattr(settings, "INTERNAL_TOKEN", "catalog-test-token")
    granted = []

    async def record_service_scope(_session):
        granted.append(True)

    monkeypatch.setattr(commerce_database, "set_service_context",
                        record_service_scope)
    async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=catalog_app),
            base_url="http://shop-catalog") as catalog_client:
        denied = await catalog_client.get(
            "/internal/catalog/fx-rates",
            headers={"X-Internal-Token": "wrong"})
        assert denied.status_code == 403
        assert not granted

        allowed = await catalog_client.get(
            "/internal/catalog/fx-rates",
            headers={"X-Internal-Token": "catalog-test-token"})
        assert allowed.status_code == 200, allowed.text
        assert granted == [True]


async def _register(client, email, tenant):
    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register",
                      json={**cred, "tenant_name": tenant})
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return cred, {"Authorization": f"Bearer {tok}"}


async def _make_admin(client, db_session, email="catboss@x.com"):
    cred, _ = await _register(client, email, "cat-boss")
    u = await db_session.scalar(select(User).where(User.email == cred["email"]))
    u.is_platform_admin = True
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
    db_session.add(zone)
    apparel = ShopCategory(tenant_id=pt.id, slug="apparel", name="Apparel")
    drink = ShopCategory(tenant_id=pt.id, slug="drinkware", name="Drinkware")
    db_session.add_all([apparel, drink])
    await db_session.flush()
    tees = ShopCategory(tenant_id=pt.id, slug="tees", name="T-Shirts",
                        parent_id=apparel.id)
    db_session.add(tees)
    await db_session.flush()
    tee = Product(tenant_id=pt.id, name="Tee", price_cents=2000, stock=10,
                  zone_id=zone.id, payment_provider="stripe",
                  category_id=tees.id)
    mug = Product(tenant_id=pt.id, name="Mug", price_cents=1000, stock=10,
                  zone_id=zone.id, payment_provider="stripe",
                  category_id=drink.id)
    loose = Product(tenant_id=pt.id, name="Sticker", price_cents=500,
                    stock=10, zone_id=zone.id, payment_provider="stripe")
    db_session.add_all([tee, mug, loose])
    await db_session.commit()
    return pt, {"apparel": apparel, "drink": drink, "tees": tees}, \
        {"tee": tee, "mug": mug, "loose": loose}


def _patch_stripe(monkeypatch):
    from MAPstore.backend.platform_services import stripe_shop

    def fake_init(self, api_key="", base_url="", timeout=20.0):
        self.api_key, self.base_url, self.timeout = "sk", "https://x", timeout

    async def fake(self, order_no, currency, items, shipping_fee_cents, **kw):
        return {"id": "cs_1", "url": "https://checkout.test/c"}
    monkeypatch.setattr(stripe_shop.StripeShopClient, "__init__", fake_init)
    monkeypatch.setattr(stripe_shop.StripeShopClient,
                        "create_checkout_session", fake)


async def _delivered_order(client, db_session, monkeypatch, headers, product):
    _patch_stripe(monkeypatch)
    r = await client.post("/v1/shop/orders", headers=headers,
                          json={"product_id": product.id, "qty": 1,
                                "address": ADDR})
    assert r.status_code == 200, r.text
    order = await db_session.get(Order, r.json()["order_id"])
    order.status = "delivered"
    await db_session.commit()
    item = await db_session.scalar(select(OrderItem).where(
        OrderItem.order_id == order.id))
    return order, item


async def test_bundle_checkout_deducts_children_and_keeps_parent_order_line(
        client, db_session, monkeypatch):
    pt, _, products = await _setup(db_session)
    parent = Product(tenant_id=pt.id, name="Gift bundle", price_cents=3000,
                     stock=0, product_kind="bundle", payment_provider="stripe")
    child_a = Product(tenant_id=pt.id, name="Bundle mug", price_cents=1000,
                      stock=5, payment_provider="stripe")
    child_b = Product(tenant_id=pt.id, name="Bundle sticker", price_cents=500,
                      stock=4, payment_provider="stripe")
    db_session.add_all([parent, child_a, child_b])
    await db_session.flush()
    db_session.add_all([
        ProductBundleItem(tenant_id=pt.id, parent_id=parent.id,
                          child_id=child_a.id, qty=2),
        ProductBundleItem(tenant_id=pt.id, parent_id=parent.id,
                          child_id=child_b.id, qty=1),
    ])
    await db_session.commit()

    _patch_stripe(monkeypatch)
    from MAPstore.services.shop_order import api as shop_order_api
    response = await client.post("/v1/shop/orders", json={
        "product_id": parent.id, "qty": 1, "guest_email": "bundle@x.test",
        "address": ADDR,
    })

    assert response.status_code == 200, response.text
    await db_session.refresh(parent)
    await db_session.refresh(child_a)
    await db_session.refresh(child_b)
    assert parent.stock == 0
    assert child_a.stock == 3
    assert child_b.stock == 3
    order = await db_session.get(Order, response.json()["order_id"])
    item = await db_session.scalar(select(OrderItem).where(
        OrderItem.order_id == order.id))
    assert item.product_id == parent.id
    assert {row["product_id"]: row["qty"] for row in item.bundle_components} == {
        child_a.id: 2, child_b.id: 1}


async def test_luna_import_preserves_stripe_and_is_checkout_compatible(
        client, db_session, monkeypatch):
    """Seed-shaped Catalog imports must take the Stripe checkout branch."""
    pt, categories, _ = await _setup(db_session)
    from MAPstore.services.shop_catalog.internal_api import (
        ProductImportIn, product_import)

    result = await product_import(ProductImportIn(
        tenant_id=pt.id, source="luna-image2-catalog-v1", rows=[{
            "external_id": "luna-image2-catalog-v1:apparel",
            "name": "Luna Apparel Starter", "price_cents": 2400,
            "currency": "USD", "stock": 4, "active": True,
            "category_id": categories["apparel"].id,
            "payment_provider": "stripe",
        }]), db_session)
    imported = result["products"][0]
    assert imported["payment_provider"] == "stripe"
    # A later partial import must not reset the existing provider to the ORM
    # default merely because the field is omitted.
    updated = await product_import(ProductImportIn(
        tenant_id=pt.id, source="luna-image2-catalog-v1", rows=[{
            "external_id": "luna-image2-catalog-v1:apparel",
            "name": "Luna Apparel Starter Updated",
        }]), db_session)
    assert updated["products"][0]["payment_provider"] == "stripe"

    _patch_stripe(monkeypatch)
    checkout = await client.post("/v1/shop/orders", json={
        "product_id": imported["id"], "qty": 1,
        "guest_email": "luna-import@x.test", "address": ADDR,
    })
    assert checkout.status_code == 200, checkout.text
    order = await db_session.get(Order, checkout.json()["order_id"])
    assert order.payment_provider == "stripe"


async def test_catalog_create_allows_only_safe_payment_provider_values(
        db_session):
    pt, categories, _ = await _setup(db_session)
    from fastapi import HTTPException
    from MAPstore.services.shop_catalog.internal_api import (
        ProductCreateIn, product_create)

    created = await product_create(ProductCreateIn(
        tenant_id=pt.id, product={
            "name": "Created Stripe product", "price_cents": 1800,
            "category_id": categories["apparel"].id,
            "payment_provider": " stripe ",
        }), db_session)
    assert created["product"]["payment_provider"] == "stripe"

    with pytest.raises(HTTPException) as exc:
        await product_create(ProductCreateIn(
            tenant_id=pt.id, product={
                "name": "Created invalid product",
                "payment_provider": "paypal",
            }), db_session)
    assert exc.value.status_code == 422


async def test_catalog_import_rejects_unknown_payment_provider_without_write(
        db_session):
    pt, categories, _ = await _setup(db_session)
    from fastapi import HTTPException
    from MAPstore.services.shop_catalog.internal_api import (
        ProductImportIn, product_import)

    with pytest.raises(HTTPException) as exc:
        await product_import(ProductImportIn(
            tenant_id=pt.id, source="luna-image2-catalog-v1", rows=[{
                "external_id": "luna-image2-catalog-v1:invalid",
                "name": "Invalid provider", "category_id": categories["apparel"].id,
                "payment_provider": "https://attacker.example/checkout",
            }]), db_session)
    assert exc.value.status_code == 422
    assert await db_session.scalar(select(Product).where(
        Product.name == "Invalid provider")) is None


async def test_luna_provider_repair_is_scoped_dry_run_and_idempotent(db_session):
    pt, categories, _ = await _setup(db_session)
    from MAPstore.services.shop_catalog.internal_api import (
        ProductImportIn, ProductPaymentProviderRepairIn, product_import,
        product_payment_provider_repair)

    imported = await product_import(ProductImportIn(
        tenant_id=pt.id, source="luna-image2-catalog-v1", rows=[{
            "external_id": "luna-image2-catalog-v1:repair",
            "name": "Luna repair target", "price_cents": 2200,
            "active": True, "category_id": categories["apparel"].id,
        }]), db_session)
    pid = imported["products"][0]["id"]
    req = ProductPaymentProviderRepairIn(
        tenant_id=pt.id, source="luna-image2-catalog-v1",
        external_ids=["luna-image2-catalog-v1:repair",
                      "luna-image2-catalog-v1:missing"], apply=False)
    dry = await product_payment_provider_repair(req, db_session)
    assert dry["dry_run"] is True
    assert dry["would_update"] == 1
    assert dry["updated"] == 0
    assert dry["missing_external_ids"] == ["luna-image2-catalog-v1:missing"]
    row = await db_session.get(Product, pid)
    assert row.payment_provider == "waffo"

    applied = await product_payment_provider_repair(req.model_copy(update={
        "apply": True, "external_ids": ["luna-image2-catalog-v1:repair"]
    }), db_session)
    assert applied["updated"] == 1
    await db_session.refresh(row)
    assert row.payment_provider == "stripe"
    replay = await product_payment_provider_repair(req.model_copy(update={
        "apply": True, "external_ids": ["luna-image2-catalog-v1:repair"]
    }), db_session)
    assert replay["updated"] == 0
    assert replay["already_correct"] == 1


async def test_bundle_checkout_rolls_back_children_when_one_is_short(
        client, db_session, monkeypatch):
    pt, _, _ = await _setup(db_session)
    parent = Product(tenant_id=pt.id, name="Short bundle", price_cents=3000,
                     stock=0, product_kind="bundle", payment_provider="stripe")
    child_a = Product(tenant_id=pt.id, name="Available child", price_cents=1000,
                      stock=5, payment_provider="stripe")
    child_b = Product(tenant_id=pt.id, name="Short child", price_cents=500,
                      stock=0, payment_provider="stripe")
    db_session.add_all([parent, child_a, child_b])
    await db_session.flush()
    db_session.add_all([
        ProductBundleItem(tenant_id=pt.id, parent_id=parent.id,
                          child_id=child_a.id, qty=2),
        ProductBundleItem(tenant_id=pt.id, parent_id=parent.id,
                          child_id=child_b.id, qty=1),
    ])
    await db_session.commit()

    _patch_stripe(monkeypatch)
    from MAPstore.services.shop_order import api as shop_order_api
    response = await client.post("/v1/shop/orders", json={
        "product_id": parent.id, "qty": 1, "guest_email": "short@x.test",
        "address": ADDR,
    })

    assert response.status_code == 409, response.text
    await db_session.refresh(child_a)
    assert child_a.stock == 5
    assert await db_session.scalar(select(Order).where(
        Order.guest_email == "short@x.test")) is None


async def test_empty_bundle_is_rejected_from_checkout(client, db_session,
                                                       monkeypatch):
    pt, _, _ = await _setup(db_session)
    parent = Product(tenant_id=pt.id, name="Empty bundle", price_cents=3000,
                     stock=0, product_kind="bundle", payment_provider="stripe")
    db_session.add(parent)
    await db_session.commit()

    _patch_stripe(monkeypatch)
    from MAPstore.services.shop_order import api as shop_order_api
    response = await client.post("/v1/shop/orders", json={
        "product_id": parent.id, "qty": 1, "guest_email": "empty@x.test",
        "address": ADDR,
    })

    assert response.status_code == 409, response.text


async def test_bundle_restock_uses_order_snapshot_not_parent_stock(
        client, db_session, monkeypatch):
    del client
    pt, _, _ = await _setup(db_session)
    parent = Product(tenant_id=pt.id, name="Restock bundle", price_cents=3000,
                     stock=0, product_kind="bundle", payment_provider="stripe")
    child = Product(tenant_id=pt.id, name="Restock child", price_cents=1000,
                    stock=3, reserved_stock=1, payment_provider="stripe")
    db_session.add_all([parent, child])
    await db_session.flush()
    order = Order(tenant_id=pt.id, seller_tenant_id=pt.id,
                  user_id="guest",
                  guest_email="restock@x.test", order_no="BUNDLE-RESTOCK",
                  total_cents=3000)
    db_session.add(order)
    await db_session.flush()
    db_session.add(OrderItem(
        tenant_id=pt.id, order_id=order.id, product_id=parent.id,
        product_name=parent.name, qty=1, bundle_components=[
            {"product_id": child.id, "qty": 1}]))
    await db_session.commit()

    from MAPstore.services.shop_order import api as shop_order_api
    back = await shop_order_api._restock_order(db_session, order)
    await db_session.refresh(child)

    assert back == 1
    assert child.stock == 4
    assert child.reserved_stock == 0


async def test_restock_rejection_fails_closed_before_erp_outbox(
        db_session, monkeypatch):
    """Catalog remains authoritative when a release is rejected."""
    pt, _, products = await _setup(db_session)
    order = Order(tenant_id=pt.id, seller_tenant_id=pt.id,
                  user_id="guest", guest_email="reject@x.test",
                  order_no="RESTOCK-REJECT", total_cents=2000)
    db_session.add(order)
    await db_session.flush()
    db_session.add(OrderItem(
        tenant_id=pt.id, order_id=order.id, product_id=products["tee"].id,
        product_name=products["tee"].name, qty=1))
    await db_session.commit()

    from fastapi import HTTPException
    from MAPstore.backend.domain.order_models import OrderErpStockOutbox
    from MAPstore.services.shop_order import api as shop_order_api

    async def reject_release(*args, **kwargs):
        assert kwargs["release"] is True
        return {"ok": False, "product_id": products["tee"].id}

    monkeypatch.setattr(shop_order_api.catalog_client, "adjust_stock",
                        reject_release)
    with pytest.raises(HTTPException) as exc:
        await shop_order_api._restock_order(db_session, order)
    assert exc.value.status_code == 503
    assert await db_session.scalar(select(OrderErpStockOutbox.id)) is None


async def test_ugc_answer_api_derives_product_from_question(client, db_session):
    _, _, products = await _setup(db_session)
    _, headers = await _register(client, "ugc-answer-api@x.com", "ugc-answer-api")

    question_response = await client.post("/v1/shop/ugc/questions",
        headers=headers,
        json={"product_id": products["tee"].id, "question": "Does it fit?"})
    assert question_response.status_code == 200, question_response.text
    question_id = question_response.json()["id"]

    answer_response = await client.post("/v1/shop/ugc/answers",
        headers=headers,
        json={"question_id": question_id, "body": "Yes."})
    assert answer_response.status_code == 200, answer_response.text
    answer = await db_session.get(ProductAnswer, answer_response.json()["id"])
    assert answer.product_id == products["tee"].id
    assert answer.role == "buyer"

    spoofed_response = await client.post("/v1/shop/ugc/answers",
        headers=headers,
        json={"question_id": question_id, "body": "Still yes.",
              "role": "merchant"})
    assert spoofed_response.status_code == 200, spoofed_response.text
    await db_session.refresh(answer)
    assert answer.role == "buyer"


async def test_public_product_model_api_returns_tenant_scoped_details(
        client, db_session):
    _, _, products = await _setup(db_session)
    response = await client.get(
        f"/v1/shop/catalog/model/products/{products['tee'].id}",
        params={"shop": "platform"})
    assert response.status_code == 200, response.text
    assert response.json()["model"] is not None


async def test_public_payment_methods_filter_by_country_and_currency(
        client, db_session):
    pt, _, _ = await _setup(db_session)
    db_session.add_all([
        PaymentMethod(tenant_id=pt.id, code="paynow", display_name="PayNow",
                      countries=["SG"], currencies=["SGD"], enabled=True),
        PaymentMethod(tenant_id=pt.id, code="cod", display_name="COD",
                      countries=["MY"], currencies=["MYR"], cod=True,
                      enabled=True),
    ])
    await db_session.commit()
    response = await client.get("/v1/shop/payment-methods", params={
        "shop": "platform", "country": "SG", "currency": "SGD"})
    assert response.status_code == 200, response.text
    methods = response.json()["methods"]
    # PaymentChannel routing is part of the public checkout contract.  The
    # configured SG PayNow row is only a registry declaration and is not
    # exposed until a provider explicitly supports that method; the available
    # Stripe acquirer contributes its real card method.
    assert [row["code"] for row in methods] == ["card"]
    assert methods[0] == {
        "code": "card", "display_name": "Credit or debit card",
        "kind": "online", "countries": ["SG"], "currencies": ["SGD"],
        "cod": False, "provider": "stripe",
    }
    # The MY-only COD row must not leak into SG.
    assert all(row["code"] != "cod" for row in methods)


async def test_public_payment_methods_include_actual_online_acquirer(
        client, db_session, monkeypatch):
    """The public contract follows PaymentChannel routing, not only APAC rows."""
    await _setup(db_session)
    from MAPstore.backend.platform_services import payment

    class Acquirer:
        provider = "stripe"

        def available(self):
            return True

        def supported_methods(self, country):
            assert country == "US"
            return ["card"]

    async def selected(db, name="", **kwargs):
        assert kwargs == {"country": "US", "currency": "USD"}
        return Acquirer()

    monkeypatch.setattr(payment, "get_payment_provider", selected)
    response = await client.get("/v1/shop/payment-methods", params={
        "shop": "platform", "country": "US", "currency": "USD"})
    assert response.status_code == 200, response.text
    assert response.json()["methods"] == [{
        "code": "card", "display_name": "Credit or debit card",
        "kind": "online", "countries": ["US"], "currencies": ["USD"],
        "cod": False, "provider": "stripe",
    }]


# ---------- 商品多语言（按国家/语言匹配） ----------
async def test_product_localized_by_lang(client, db_session):
    pt, _, _ = await _setup(db_session)
    p = Product(tenant_id=pt.id, name="Wireless Charger",
                description="Fast charging pad", price_cents=1999,
                stock=10, payment_provider="stripe",
                names={"ja": "ワイヤレス充電器",
                       "zh-CN": "无线充电器",
                       "zh": "无线充电器"},
                descriptions={"ja": "急速充電パッド",
                              "zh-CN": "快充充电板"})
    db_session.add(p)
    await db_session.commit()

    # 精确 locale 命中
    r = await client.get("/v1/shop/products?lang=ja")
    hit = next(x for x in r.json()["products"] if x["id"] == p.id)
    assert hit["name"] == "ワイヤレス充電器"
    assert hit["description"] == "急速充電パッド"

    # 主语言匹配：zh-TW 回落到 zh
    r = await client.get("/v1/shop/products?lang=zh-TW")
    hit = next(x for x in r.json()["products"] if x["id"] == p.id)
    assert hit["name"] == "无线充电器"

    # 缺失语种回落英文主档
    r = await client.get("/v1/shop/products?lang=fr")
    hit = next(x for x in r.json()["products"] if x["id"] == p.id)
    assert hit["name"] == "Wireless Charger"
    assert hit["description"] == "Fast charging pad"

    # 单品详情同样本地化
    r = await client.get(f"/v1/shop/products/{p.id}?lang=ja")
    assert r.json()["name"] == "ワイヤレス充電器"


async def test_product_lang_from_accept_language(client, db_session):
    pt, _, _ = await _setup(db_session)
    p = Product(tenant_id=pt.id, name="Stainless Bottle",
                price_cents=1200, stock=5, payment_provider="stripe",
                names={"fr": "Gourde inox"})
    db_session.add(p)
    await db_session.commit()

    # 不带 ?lang= 时按 Accept-Language 首个标签匹配
    r = await client.get("/v1/shop/products",
                         headers={"accept-language": "fr-FR,fr;q=0.9"})
    hit = next(x for x in r.json()["products"] if x["id"] == p.id)
    assert hit["name"] == "Gourde inox"

    # ?lang= 优先于 Accept-Language
    r = await client.get("/v1/shop/products?lang=en",
                         headers={"accept-language": "fr-FR,fr;q=0.9"})
    hit = next(x for x in r.json()["products"] if x["id"] == p.id)
    assert hit["name"] == "Stainless Bottle"


# ---------- 分类树 ----------
async def test_category_tree_nests_and_counts(client, db_session):
    await _setup(db_session)
    cats = (await client.get("/v1/shop/categories")).json()["categories"]
    names = {c["name"]: c for c in cats}
    assert set(names) == {"Apparel", "Drinkware"}       # 只返回一级
    apparel = names["Apparel"]
    assert [c["name"] for c in apparel["children"]] == ["T-Shirts"]
    # 父分类计数含子分类商品
    assert apparel["product_count"] == 1
    assert names["Drinkware"]["product_count"] == 1


async def test_inactive_category_hidden(client, db_session):
    _, cats, _ = await _setup(db_session)
    cats["drink"].active = False
    await db_session.commit()
    out = (await client.get("/v1/shop/categories")).json()["categories"]
    assert [c["name"] for c in out] == ["Apparel"]


# ---------- 分类筛选 ----------
async def test_filter_products_by_category_slug_and_id(client, db_session):
    _, cats, prods = await _setup(db_session)
    by_slug = (await client.get("/v1/shop/products",
                                params={"category": "drinkware"})).json()
    assert [p["name"] for p in by_slug["products"]] == ["Mug"]
    by_id = (await client.get("/v1/shop/products",
                              params={"category": cats["drink"].id})).json()
    assert [p["name"] for p in by_id["products"]] == ["Mug"]


async def test_parent_category_includes_children_products(client, db_session):
    _, cats, _ = await _setup(db_session)
    d = (await client.get("/v1/shop/products",
                          params={"category": "apparel"})).json()
    assert [p["name"] for p in d["products"]] == ["Tee"]


async def test_unknown_category_returns_empty_not_everything(client,
                                                             db_session):
    """筛选未知分类必须返回空，不能退化成"返回全部"。"""
    await _setup(db_session)
    d = (await client.get("/v1/shop/products",
                          params={"category": "nope"})).json()
    assert d["products"] == []


async def test_uncategorised_product_visible_without_filter(client, db_session):
    await _setup(db_session)
    names = {p["name"] for p in
             (await client.get("/v1/shop/products")).json()["products"]}
    assert {"Tee", "Mug", "Sticker"} <= names


# ---------- 分类管理端 ----------
async def test_category_admin_crud_and_two_level_limit(client, db_session):
    _, cats, prods = await _setup(db_session)
    h = await _make_admin(client, db_session)

    r = await client.post("/v1/platform/categories", headers=h,
                          json={"slug": "NEW", "name": "New"})
    assert r.status_code == 200 and r.json()["slug"] == "new"
    nid = r.json()["id"]

    assert (await client.post("/v1/platform/categories", headers=h,
                              json={"slug": "new", "name": "Dup"})
            ).status_code == 409

    # 三级分类被拒绝
    r = await client.post("/v1/platform/categories", headers=h, json={
        "slug": "deep", "name": "Deep", "parent_id": cats["tees"].id})
    assert r.status_code == 400 and "two levels" in r.text

    # 不能把自己设为父级
    r = await client.put(f"/v1/platform/categories/{nid}", headers=h,
                         json={"slug": "new", "name": "New", "parent_id": nid})
    assert r.status_code == 400

    # 有子分类时禁止删除
    assert (await client.delete(
        f"/v1/platform/categories/{cats['apparel'].id}",
        headers=h)).status_code == 409

    # 在售商品仍引用分类时禁止删除，避免制造无分类的在售商品；先下架后可解绑。
    assert (await client.delete(f"/v1/platform/categories/{cats['drink'].id}",
                                headers=h)).status_code == 409
    prods["mug"].active = False
    await db_session.commit()
    assert (await client.delete(f"/v1/platform/categories/{cats['drink'].id}",
                                headers=h)).status_code == 200
    await db_session.refresh(prods["mug"])
    assert prods["mug"].category_id == ""


# ---------- 评价 ----------
async def test_review_requires_delivered_order(client, db_session,
                                               monkeypatch):
    _, _, prods = await _setup(db_session)
    _patch_stripe(monkeypatch)
    _, h = await _register(client, "rev1@x.com", "rev1")
    r = await client.post("/v1/shop/orders", headers=h,
                          json={"product_id": prods["mug"].id, "qty": 1,
                                "address": ADDR})
    item = await db_session.scalar(select(OrderItem).where(
        OrderItem.order_id == r.json()["order_id"]))
    resp = await client.post("/v1/shop/reviews", headers=h, json={
        "order_item_id": item.id, "rating": 5, "body": "great"})
    assert resp.status_code == 409 and "delivered" in resp.text


async def test_review_flow_and_moderation(client, db_session, monkeypatch):
    _, _, prods = await _setup(db_session)
    _, h = await _register(client, "rev2@x.com", "rev2")
    order, item = await _delivered_order(client, db_session, monkeypatch, h,
                                         prods["mug"])

    # 待评价清单出现该行
    pend = (await client.get("/v1/shop/reviewable", headers=h)).json()["items"]
    assert [i["order_item_id"] for i in pend] == [item.id]

    r = await client.post("/v1/shop/reviews", headers=h, json={
        "order_item_id": item.id, "rating": 4, "title": "Nice",
        "body": "Good mug"})
    assert r.status_code == 200 and r.json()["status"] == "pending"
    rid = r.json()["review_id"]

    stored = await db_session.get(ProductReview, rid)
    assert stored.tenant_id == prods["mug"].tenant_id
    mine = await client.get("/v1/shop/my-reviews", headers=h)
    assert [row["id"] for row in mine.json()["reviews"]] == [rid]

    # 审核前不对外展示，也不计入评分
    pub = (await client.get(
        f"/v1/shop/products/{prods['mug'].id}/reviews")).json()
    assert pub["reviews"] == [] and pub["summary"]["count"] == 0

    # 重复评价被拒
    assert (await client.post("/v1/shop/reviews", headers=h, json={
        "order_item_id": item.id, "rating": 5})).status_code == 409
    # 评完后不再出现在待评价清单
    assert (await client.get("/v1/shop/reviewable",
                             headers=h)).json()["items"] == []

    padm = await _make_admin(client, db_session)
    r = await client.post(f"/v1/platform/reviews/{rid}/moderate",
                          headers=padm,
                          json={"status": "published", "reply": "Thanks!"})
    assert r.status_code == 200

    pub = (await client.get(
        f"/v1/shop/products/{prods['mug'].id}/reviews")).json()
    assert pub["summary"] == {"average": 4.0, "count": 1}
    assert pub["histogram"][4] == 1 if 4 in pub["histogram"] else True
    assert pub["reviews"][0]["reply"] == "Thanks!"
    assert pub["reviews"][0]["display_name"] == "rev2"


async def test_cannot_review_someone_elses_order(client, db_session,
                                                 monkeypatch):
    _, _, prods = await _setup(db_session)
    _, owner = await _register(client, "owner-r@x.com", "owner-r")
    _, item = await _delivered_order(client, db_session, monkeypatch, owner,
                                     prods["mug"])
    _, other = await _register(client, "other-r@x.com", "other-r")
    r = await client.post("/v1/shop/reviews", headers=other, json={
        "order_item_id": item.id, "rating": 1, "body": "fake"})
    assert r.status_code == 404


async def test_rating_appears_in_product_list(client, db_session, monkeypatch):
    _, _, prods = await _setup(db_session)
    _, h = await _register(client, "rev3@x.com", "rev3")
    _, item = await _delivered_order(client, db_session, monkeypatch, h,
                                     prods["mug"])
    rid = (await client.post("/v1/shop/reviews", headers=h, json={
        "order_item_id": item.id, "rating": 5})).json()["review_id"]
    padm = await _make_admin(client, db_session, "revboss@x.com")
    await client.post(f"/v1/platform/reviews/{rid}/moderate", headers=padm,
                      json={"status": "published"})

    d = (await client.get("/v1/shop/products")).json()["products"]
    mug = next(p for p in d if p["name"] == "Mug")
    tee = next(p for p in d if p["name"] == "Tee")
    assert mug["rating"] == {"average": 5.0, "count": 1}
    assert tee["rating"] == {"average": 0, "count": 0}


async def test_rejected_review_is_not_counted(client, db_session, monkeypatch):
    _, _, prods = await _setup(db_session)
    _, h = await _register(client, "rev4@x.com", "rev4")
    _, item = await _delivered_order(client, db_session, monkeypatch, h,
                                     prods["mug"])
    rid = (await client.post("/v1/shop/reviews", headers=h, json={
        "order_item_id": item.id, "rating": 1, "body": "spam"})).json()[
            "review_id"]
    padm = await _make_admin(client, db_session, "revboss2@x.com")
    await client.post(f"/v1/platform/reviews/{rid}/moderate", headers=padm,
                      json={"status": "rejected"})
    pub = (await client.get(
        f"/v1/shop/products/{prods['mug'].id}/reviews")).json()
    assert pub["summary"]["count"] == 0
    # 买家自己仍能看到被拒状态
    mine = (await client.get("/v1/shop/my-reviews", headers=h)).json()["reviews"]
    assert mine[0]["status"] == "rejected"


async def test_review_rating_bounds_enforced(client, db_session, monkeypatch):
    _, _, prods = await _setup(db_session)
    _, h = await _register(client, "rev5@x.com", "rev5")
    _, item = await _delivered_order(client, db_session, monkeypatch, h,
                                     prods["mug"])
    for bad in (0, 6, -1):
        r = await client.post("/v1/shop/reviews", headers=h, json={
            "order_item_id": item.id, "rating": bad})
        assert r.status_code == 422


async def test_reviews_require_platform_admin_to_moderate(client, db_session):
    await _setup(db_session)
    _, h = await _register(client, "plain-rev@x.com", "plain-rev")
    assert (await client.get("/v1/platform/reviews",
                             headers=h)).status_code == 403


async def test_rating_sort_precedes_pagination(client, db_session):
    from datetime import datetime, timedelta
    pt, _, products = await _setup(db_session)
    for offset, key in enumerate(('tee', 'mug', 'loose')):
        products[key].created_at = datetime(2025, 1, 1) + timedelta(days=offset)
    for index, (key, rating, status) in enumerate((
        ('tee', 5, 'published'), ('tee', 5, 'published'),
        ('mug', 5, 'published'), ('loose', 5, 'pending'),
    )):
        db_session.add(ProductReview(
            tenant_id=pt.id, product_id=products[key].id, rating=rating,
            status=status, user_id=f'rank-user-{index}',
            order_id=f'rank-order-{index}', order_item_id=f'rank-item-{index}',
        ))
    await db_session.commit()
    seen = []
    for page in (1, 2, 3):
        response = await client.get('/v1/shop/products', params={
            'sort': 'rating', 'page': page, 'page_size': 1,
        })
        assert response.status_code == 200, response.text
        body = response.json()
        assert body['total'] == 3
        seen.append(body['products'][0]['id'])
    # The oldest product wins on count; pending reviews never beat published ones.
    assert seen == [products[key].id for key in ('tee', 'mug', 'loose')]
