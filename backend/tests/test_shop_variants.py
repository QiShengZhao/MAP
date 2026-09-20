"""商品规格（SKU）：库存下沉、价格/重量继承、订单快照、超卖防护。"""
import pytest
from sqlalchemy import select

from thor.domain.models import Tenant, User, PLATFORM_TENANT_SLUG
from MAPstore.backend.domain.catalog_models import Product, ProductVariant
from MAPstore.backend.domain.commerce_order_models import Order, OrderItem, ShippingZone
from MAPstore.backend.domain.order_models import CheckoutSaga

pytestmark = pytest.mark.asyncio

ADDR = {"name": "John", "phone": "1", "country": "US", "state": "CA",
        "city": "LA", "line1": "1 Main St", "zip": "90001"}


# ---------- 纯函数 ----------
def test_variant_label_renders_options_in_order():
    from MAPstore.services.shop_order.api import _variant_label

    class V:
        options = {"Size": "M", "Color": "Black"}
    assert _variant_label(V()) == "Size: M / Color: Black"


def test_variant_label_skips_empty_and_bad_shapes():
    from MAPstore.services.shop_order.api import _variant_label

    class V:
        options = {"Size": "M", "Color": "", "Note": None}
    assert _variant_label(V()) == "Size: M"

    class Bad:
        options = ["not", "a", "dict"]
    assert _variant_label(Bad()) == ""

    class Empty:
        options = None
    assert _variant_label(Empty()) == ""


def test_variant_price_and_weight_inherit_when_zero():
    from MAPstore.services.shop_order.api import _variant_price, _variant_weight

    class P:
        price_cents = 1000
        weight_g = 300

    class V:
        price_cents = 0
        weight_g = 0
    p, v = P(), V()
    assert _variant_price(p, v) == 1000 and _variant_weight(p, v) == 300
    v.price_cents, v.weight_g = 1500, 450
    assert _variant_price(p, v) == 1500 and _variant_weight(p, v) == 450
    # 无规格时一律取主档
    assert _variant_price(p, None) == 1000 and _variant_weight(p, None) == 300


def test_total_weight_accepts_both_line_shapes():
    from MAPstore.services.shop_order.api import _total_weight

    class P:
        weight_g = 100

    class V:
        weight_g = 250
    # 旧两元组
    assert _total_weight([(P(), 3)]) == 300
    # 新三元组：规格自带重量优先
    assert _total_weight([(P(), V(), 2)]) == 500
    # 规格重量为 0 时继承主档
    v0 = V(); v0.weight_g = 0
    assert _total_weight([(P(), v0, 2)]) == 200


# ---------- 装配 ----------
async def _register(client, email, tenant):
    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register",
                      json={**cred, "tenant_name": tenant})
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return cred, {"Authorization": f"Bearer {tok}"}


async def _make_admin(client, db_session, email="varboss@x.com"):
    cred, _ = await _register(client, email, "var-boss")
    u = await db_session.scalar(select(User).where(User.email == cred["email"]))
    u.is_platform_admin = True
    await db_session.commit()
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


async def _setup(db_session, with_variants=True):
    pt = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    if not pt:
        pt = Tenant(name="平台自营", slug=PLATFORM_TENANT_SLUG,
                    plan="enterprise")
        db_session.add(pt)
        await db_session.flush()
    zone = ShippingZone(tenant_id=pt.id, name="NA", countries=["US"],
                        base_fee_cents=500, addl_item_fee_cents=100)
    db_session.add(zone)
    await db_session.flush()
    product = Product(tenant_id=pt.id, name="T-Shirt", price_cents=2000,
                      stock=0 if with_variants else 10, weight_g=200,
                      zone_id=zone.id, payment_provider="stripe",
                      option_names=["Size"] if with_variants else [])
    db_session.add(product)
    await db_session.flush()
    variants = []
    if with_variants:
        for sku, size, price, stock, wg in [
                ("TS-S", "S", 0, 3, 0), ("TS-M", "M", 0, 5, 0),
                ("TS-XL", "XL", 2500, 2, 320)]:
            v = ProductVariant(tenant_id=pt.id, product_id=product.id, sku=sku,
                               options={"Size": size}, price_cents=price,
                               stock=stock, weight_g=wg)
            db_session.add(v)
            variants.append(v)
    await db_session.commit()
    return pt, product, variants


def _patch_stripe(monkeypatch, sink=None):
    from MAPstore.backend.platform_services import stripe_shop

    def fake_init(self, api_key="", base_url="", timeout=20.0):
        self.api_key, self.base_url, self.timeout = "sk", "https://x", timeout

    async def fake(self, order_no, currency, items, shipping_fee_cents, **kw):
        if sink is not None:
            sink.append(items)
        return {"id": "cs_1", "url": "https://checkout.test/c"}
    monkeypatch.setattr(stripe_shop.StripeShopClient, "__init__", fake_init)
    monkeypatch.setattr(stripe_shop.StripeShopClient,
                        "create_checkout_session", fake)


# ---------- 商品视图 ----------
async def test_product_list_aggregates_variant_price_and_stock(client,
                                                               db_session):
    await _setup(db_session)
    d = (await client.get("/v1/shop/products")).json()["products"]
    p = next(x for x in d if x["name"] == "T-Shirt")
    assert p["price_cents"] == 2000        # 最低价（S/M 继承主档）
    assert p["price_from"] is True         # 存在多档价，前端应显示"起"
    assert p["stock"] == 10                # 3 + 5 + 2
    assert p["in_stock"] is True
    assert len(p["variants"]) == 3
    xl = next(v for v in p["variants"] if v["sku"] == "TS-XL")
    assert xl["price_cents"] == 2500 and xl["weight_g"] == 320
    s = next(v for v in p["variants"] if v["sku"] == "TS-S")
    assert s["price_cents"] == 2000 and s["weight_g"] == 200   # 继承主档


async def test_product_without_variants_unchanged(client, db_session):
    await _setup(db_session, with_variants=False)
    d = (await client.get("/v1/shop/products")).json()["products"]
    p = next(x for x in d if x["name"] == "T-Shirt")
    assert p["variants"] == [] and p["stock"] == 10
    assert p["price_from"] is False


async def test_sold_out_variants_make_product_out_of_stock(client, db_session):
    _, product, variants = await _setup(db_session)
    for v in variants:
        v.stock = 0
    await db_session.commit()
    d = (await client.get(f"/v1/shop/products/{product.id}")).json()
    assert d["stock"] == 0 and d["in_stock"] is False


# ---------- 下单校验 ----------
async def test_order_requires_variant_when_product_has_them(client, db_session,
                                                            monkeypatch):
    _, product, variants = await _setup(db_session)
    _patch_stripe(monkeypatch)
    _, h = await _register(client, "v1@x.com", "v1")
    checkout_key = "variant-required-retry"
    r = await client.post("/v1/shop/orders",
                          headers={**h, "Idempotency-Key": checkout_key},
                          json={"product_id": product.id, "qty": 1,
                                "address": ADDR})
    assert r.status_code == 400 and "variant required" in r.text
    # Client validation errors must not reserve the key or leave a recoverable
    # looking saga that prevents the buyer from correcting the same checkout.
    assert await db_session.scalar(select(CheckoutSaga).where(
        CheckoutSaga.checkout_key == checkout_key)) is None

    retry = await client.post(
        "/v1/shop/orders",
        headers={**h, "Idempotency-Key": checkout_key},
        json={"product_id": product.id, "variant_id": variants[0].id,
              "qty": 1, "address": ADDR})
    assert retry.status_code == 200, retry.text
    saga = await db_session.scalar(select(CheckoutSaga).where(
        CheckoutSaga.checkout_key == checkout_key))
    assert saga is not None and saga.status == "committed"


async def test_order_rejects_variant_for_plain_product(client, db_session,
                                                       monkeypatch):
    _, product, _ = await _setup(db_session, with_variants=False)
    _patch_stripe(monkeypatch)
    _, h = await _register(client, "v2@x.com", "v2")
    r = await client.post("/v1/shop/orders", headers=h,
                          json={"product_id": product.id, "variant_id": "x",
                                "qty": 1, "address": ADDR})
    assert r.status_code == 400 and "no variants" in r.text


async def test_order_rejects_variant_of_other_product(client, db_session,
                                                      monkeypatch):
    pt, product, variants = await _setup(db_session)
    other = Product(tenant_id=pt.id, name="Mug", price_cents=900, stock=1,
                    payment_provider="stripe", zone_id=product.zone_id)
    db_session.add(other)
    await db_session.flush()
    ov = ProductVariant(tenant_id=pt.id, product_id=other.id, sku="MUG-1",
                        options={"Size": "One"}, stock=1)
    db_session.add(ov)
    await db_session.commit()
    _patch_stripe(monkeypatch)
    _, h = await _register(client, "v3@x.com", "v3")
    r = await client.post("/v1/shop/orders", headers=h,
                          json={"product_id": product.id,
                                "variant_id": ov.id, "qty": 1,
                                "address": ADDR})
    assert r.status_code == 404


# ---------- 库存与快照 ----------
async def test_order_deducts_variant_stock_only(client, db_session,
                                                monkeypatch):
    _, product, variants = await _setup(db_session)
    m = next(v for v in variants if v.sku == "TS-M")
    _patch_stripe(monkeypatch)
    _, h = await _register(client, "v4@x.com", "v4")
    r = await client.post("/v1/shop/orders", headers=h,
                          json={"product_id": product.id, "variant_id": m.id,
                                "qty": 2, "address": ADDR})
    assert r.status_code == 200, r.text
    await db_session.refresh(m)
    await db_session.refresh(product)
    assert m.stock == 3            # 5 - 2
    assert product.stock == 0      # 主档不动

    item = await db_session.scalar(select(OrderItem).where(
        OrderItem.order_id == r.json()["order_id"]))
    assert item.variant_id == m.id and item.variant_sku == "TS-M"
    assert item.variant_label == "Size: M"
    assert item.unit_price_cents == 2000


async def test_variant_price_and_weight_drive_order_totals(client, db_session,
                                                           monkeypatch):
    _, product, variants = await _setup(db_session)
    xl = next(v for v in variants if v.sku == "TS-XL")
    _patch_stripe(monkeypatch)
    _, h = await _register(client, "v5@x.com", "v5")
    r = await client.post("/v1/shop/orders", headers=h,
                          json={"product_id": product.id, "variant_id": xl.id,
                                "qty": 2, "address": ADDR})
    assert r.status_code == 200, r.text
    order = await db_session.get(Order, r.json()["order_id"])
    assert order.subtotal_cents == 5000        # 2 × 25.00（规格价）


async def test_variant_oversell_is_blocked(client, db_session, monkeypatch):
    _, product, variants = await _setup(db_session)
    xl = next(v for v in variants if v.sku == "TS-XL")   # 库存 2
    _patch_stripe(monkeypatch)
    _, h = await _register(client, "v6@x.com", "v6")
    r = await client.post("/v1/shop/orders", headers=h,
                          json={"product_id": product.id, "variant_id": xl.id,
                                "qty": 3, "address": ADDR})
    assert r.status_code == 409 and "out of stock" in r.text
    await db_session.refresh(xl)
    assert xl.stock == 2, "失败下单不得扣减库存"


async def test_multi_variant_order_rolls_back_on_partial_shortage(
        client, db_session, monkeypatch):
    """一行缺货时，已扣的其它 SKU 必须回补，不能留下半扣状态。"""
    _, product, variants = await _setup(db_session)
    m = next(v for v in variants if v.sku == "TS-M")     # 5 件
    xl = next(v for v in variants if v.sku == "TS-XL")   # 2 件
    _patch_stripe(monkeypatch)
    _, h = await _register(client, "v7@x.com", "v7")
    r = await client.post("/v1/shop/orders", headers=h, json={
        "items": [{"product_id": product.id, "variant_id": m.id, "qty": 2},
                  {"product_id": product.id, "variant_id": xl.id, "qty": 9}],
        "address": ADDR})
    assert r.status_code == 409
    await db_session.refresh(m)
    await db_session.refresh(xl)
    assert m.stock == 5 and xl.stock == 2


async def test_same_product_different_variants_are_separate_lines(
        client, db_session, monkeypatch):
    _, product, variants = await _setup(db_session)
    s = next(v for v in variants if v.sku == "TS-S")
    m = next(v for v in variants if v.sku == "TS-M")
    sink = []
    _patch_stripe(monkeypatch, sink)
    _, h = await _register(client, "v8@x.com", "v8")
    r = await client.post("/v1/shop/orders", headers=h, json={
        "items": [{"product_id": product.id, "variant_id": s.id, "qty": 1},
                  {"product_id": product.id, "variant_id": m.id, "qty": 1}],
        "address": ADDR})
    assert r.status_code == 200, r.text
    items = (await db_session.scalars(select(OrderItem).where(
        OrderItem.order_id == r.json()["order_id"]))).all()
    assert len(items) == 2
    assert {i.variant_sku for i in items} == {"TS-S", "TS-M"}
    # Stripe 行项目名要带规格，买家能看清买的是哪个 SKU
    assert any("Size: S" in it["name"] for it in sink[0])


async def test_cancel_restocks_variant_not_product(client, db_session,
                                                   monkeypatch):
    _, product, variants = await _setup(db_session)
    m = next(v for v in variants if v.sku == "TS-M")
    _patch_stripe(monkeypatch)
    _, h = await _register(client, "v9@x.com", "v9")
    oid = (await client.post("/v1/shop/orders", headers=h,
                             json={"product_id": product.id,
                                   "variant_id": m.id, "qty": 2,
                                   "address": ADDR})).json()["order_id"]
    await db_session.refresh(m)
    assert m.stock == 3
    assert (await client.post(f"/v1/shop/orders/{oid}/cancel",
                              headers=h)).status_code == 200
    await db_session.refresh(m)
    await db_session.refresh(product)
    assert m.stock == 5, "取消应回补到 SKU"
    assert product.stock == 0, "主档不应被误加库存"


# ---------- 试算 ----------
async def test_quote_uses_variant_weight_and_price(client, db_session):
    _, product, variants = await _setup(db_session)
    xl = next(v for v in variants if v.sku == "TS-XL")   # 320g / 25.00
    m = next(v for v in variants if v.sku == "TS-M")     # 继承 200g / 20.00
    q_xl = (await client.get("/v1/shop/quote", params={
        "product_id": product.id, "variant_id": xl.id,
        "country": "US", "qty": 2})).json()
    q_m = (await client.get("/v1/shop/quote", params={
        "product_id": product.id, "variant_id": m.id,
        "country": "US", "qty": 2})).json()
    assert q_xl["total_weight_g"] == 640 and q_m["total_weight_g"] == 400
    assert q_xl["subtotal_cents"] == 5000 and q_m["subtotal_cents"] == 4000


async def test_quote_items_param_supports_variant_syntax(client, db_session):
    _, product, variants = await _setup(db_session)
    s = next(v for v in variants if v.sku == "TS-S")
    xl = next(v for v in variants if v.sku == "TS-XL")
    q = (await client.get("/v1/shop/quote", params={
        "country": "US",
        "items": f"{product.id}~{s.id}:1,{product.id}~{xl.id}:1"})).json()
    assert q["total_weight_g"] == 200 + 320
    assert q["subtotal_cents"] == 2000 + 2500


# ---------- 管理端规格 CRUD ----------
async def test_variant_admin_crud(client, db_session):
    _, product, _ = await _setup(db_session, with_variants=False)
    h = await _make_admin(client, db_session)

    r = await client.post(f"/v1/platform/products/{product.id}/variants",
                          headers=h, json={"sku": "NEW-1",
                                           "options": {"Size": "L"},
                                           "stock": 7, "price_cents": 3000})
    assert r.status_code == 200, r.text
    vid = r.json()["id"]

    # SKU 租户内唯一
    assert (await client.post(f"/v1/platform/products/{product.id}/variants",
                              headers=h,
                              json={"sku": "NEW-1"})).status_code == 409

    r = await client.put(f"/v1/platform/variants/{vid}", headers=h,
                         json={"sku": "NEW-1", "options": {"Size": "L"},
                               "stock": 2, "active": False})
    assert r.status_code == 409  # inventory changes require an audited movement
    r = await client.put(f"/v1/platform/variants/{vid}", headers=h,
                         json={"sku": "NEW-1", "options": {"Size": "L"}, "active": False})
    assert r.status_code == 200 and r.json()["stock"] == 7

    rows = (await client.get(f"/v1/platform/products/{product.id}/variants",
                             headers=h)).json()["variants"]
    assert len(rows) == 1 and rows[0]["active"] is False
    # 已停用的规格不再对买家可见
    pub = (await client.get(f"/v1/shop/products/{product.id}")).json()
    assert pub["variants"] == []

    assert (await client.delete(f"/v1/platform/variants/{vid}",
                                headers=h)).status_code == 200


async def test_variant_delete_blocked_by_open_order(client, db_session,
                                                    monkeypatch):
    """有未完结订单引用时禁止硬删，否则退款回补库存会找不到归属。"""
    _, product, variants = await _setup(db_session)
    m = next(v for v in variants if v.sku == "TS-M")
    _patch_stripe(monkeypatch)
    _, bh = await _register(client, "vdel@x.com", "vdel")
    await client.post("/v1/shop/orders", headers=bh,
                      json={"product_id": product.id, "variant_id": m.id,
                            "qty": 1, "address": ADDR})
    h = await _make_admin(client, db_session, "vdelboss@x.com")
    r = await client.delete(f"/v1/platform/variants/{m.id}", headers=h)
    assert r.status_code == 409 and "open orders" in r.text


async def test_deleting_product_removes_its_variants(client, db_session):
    _, product, variants = await _setup(db_session)
    h = await _make_admin(client, db_session, "vprod@x.com")
    assert (await client.delete(f"/v1/platform/products/{product.id}",
                                headers=h)).status_code == 200
    left = (await db_session.scalars(select(ProductVariant).where(
        ProductVariant.product_id == product.id))).all()
    assert left == []
