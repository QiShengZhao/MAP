"""商家店铺（Shopify 式多商家）：/v1/shop 店铺维度测试。

覆盖：平台默认店铺惰性创建、商家店铺商品可见性（slug/租户 id）、
非 active 店铺 404、按店铺下单（默认平台店铺行为不变）。
"""
import pytest
from sqlalchemy import select

from MAPstore.backend.domain import erp_models  # noqa: F401  注册 ERP 表（shop-apply 写 erp_audit_events）
from thor.domain.models import (PLATFORM_TENANT_SLUG, SellerShop, Tenant,
                               TenantMember, User)
from MAPstore.backend.domain.c6_ugc_models import ProductQuestion
from MAPstore.backend.domain.catalog_models import Product
from MAPstore.backend.domain.commerce_order_models import Order, ShippingZone

pytestmark = pytest.mark.asyncio

ADDR = {"name": "John", "phone": "1", "country": "US", "state": "CA",
        "city": "LA", "line1": "1 Main St", "zip": "90001"}


async def _register(client, email, tenant):
    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    reg = (await client.post("/v1/auth/register",
                             json={**cred, "tenant_name": tenant})).json()
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return reg, {"Authorization": f"Bearer {tok}"}


def _patch_stripe(monkeypatch):
    from MAPstore.backend.platform_services import stripe_shop

    def fake_init(self, api_key="", base_url="", timeout=20.0):
        self.api_key, self.base_url, self.timeout = "sk", "https://x", timeout

    async def fake(self, order_no, currency, items, shipping_fee_cents, **kw):
        return {"id": "cs_1", "url": "https://checkout.test/c"}

    monkeypatch.setattr(stripe_shop.StripeShopClient, "__init__", fake_init)
    monkeypatch.setattr(stripe_shop.StripeShopClient,
                        "create_checkout_session", fake)


async def _platform_tenant(db):
    pt = await db.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    if not pt:
        pt = Tenant(name="平台自营", slug=PLATFORM_TENANT_SLUG,
                    plan="enterprise")
        db.add(pt)
        await db.flush()
    return pt


async def _mk_shop_catalog(db, tid: str, products: list[tuple[str, int]]):
    """给租户建运费分区 + 商品。"""
    zone = ShippingZone(tenant_id=tid, name="US", countries=["US"],
                        base_fee_cents=300, addl_item_fee_cents=100)
    db.add(zone)
    await db.flush()
    for name, price in products:
        db.add(Product(tenant_id=tid, name=name, price_cents=price, stock=10,
                       zone_id=zone.id, payment_provider="stripe"))
    await db.commit()


async def _names(client, params=None):
    r = await client.get("/v1/shop/products", params=params)
    assert r.status_code == 200
    return [p["name"] for p in r.json()["products"]]


async def test_platform_shop_lazy_created(client, db_session):
    """首次浏览商品 → 平台默认店铺惰性创建（active, slug=platform, 抽成 0）。"""
    r = await client.get("/v1/shop/products")
    assert r.status_code == 200
    pt = await _platform_tenant(db_session)
    shop = await db_session.scalar(select(SellerShop).where(
        SellerShop.tenant_id == pt.id))
    assert shop is not None
    assert shop.status == "active"
    assert shop.store_slug == "platform"
    assert shop.commission_rate_bps == 0


async def test_seller_shop_product_visibility(client, db_session):
    """平台商品默认可见；商家商品按店铺 slug/租户 id 可见、默认不可见。"""
    pt = await _platform_tenant(db_session)
    await _mk_shop_catalog(db_session, pt.id, [("Platform Item", 1000)])

    # 平台默认可见
    assert "Platform Item" in await _names(client)

    # 商家：租户 + active 店铺 + 商品
    reg, _h = await _register(client, "seller1@x.com", "seller-1")
    stid = reg["tenant_id"]
    await _mk_shop_catalog(db_session, stid, [("Seller Item", 2000)])
    db_session.add(SellerShop(tenant_id=stid, store_name="Seller One",
                              store_slug="seller-one", status="active",
                              commission_rate_bps=500))
    await db_session.commit()

    # 默认（平台店铺）看不到商家商品
    assert "Seller Item" not in await _names(client)
    # 按店铺 slug 可见
    assert "Seller Item" in await _names(client, {"shop": "seller-one"})
    # 按卖家租户 id 可见
    assert "Seller Item" in await _names(client, {"shop": stid})
    # 商家店铺下看不到平台商品
    assert "Platform Item" not in await _names(client, {"shop": "seller-one"})
    # 不存在的店铺 → 404
    r = await client.get("/v1/shop/products", params={"shop": "ghost-shop"})
    assert r.status_code == 404


async def test_seller_shop_detail_and_order(client, db_session, monkeypatch):
    """详情按店铺校验；下单默认平台店铺、显式 shop 可买商家商品。"""
    _patch_stripe(monkeypatch)
    pt = await _platform_tenant(db_session)
    await _mk_shop_catalog(db_session, pt.id, [("Platform Item", 1000)])
    reg, h = await _register(client, "seller2@x.com", "seller-2")
    stid = reg["tenant_id"]
    await _mk_shop_catalog(db_session, stid, [("Seller Item", 2000)])
    db_session.add(SellerShop(tenant_id=stid, store_name="Seller Two",
                              store_slug="seller-two", status="active",
                              commission_rate_bps=500))
    await db_session.commit()
    seller_product = await db_session.scalar(select(Product).where(
        Product.tenant_id == stid))
    platform_product = await db_session.scalar(select(Product).where(
        Product.tenant_id == pt.id))

    # 详情：默认店铺下商家商品 404，带 shop 参数可看
    r = await client.get(f"/v1/shop/products/{seller_product.id}")
    assert r.status_code == 404
    r = await client.get(f"/v1/shop/products/{seller_product.id}",
                         params={"shop": "seller-two"})
    assert r.status_code == 200 and r.json()["name"] == "Seller Item"

    # 下单：不带 shop 买商家商品 → 404（默认平台店铺）
    r = await client.post("/v1/shop/orders", headers=h, json={
        "product_id": seller_product.id, "qty": 1, "address": ADDR})
    assert r.status_code == 404

    # 下单：带 shop 买商家商品 → 成功
    r = await client.post("/v1/shop/orders", headers=h, json={
        "product_id": seller_product.id, "qty": 1, "address": ADDR,
        "shop": "seller-two"})
    assert r.status_code == 200, r.text

    # 下单：默认店铺买平台商品 → 成功（行为不变）
    r = await client.post("/v1/shop/orders", headers=h, json={
        "product_id": platform_product.id, "qty": 1, "address": ADDR})
    assert r.status_code == 200, r.text


async def test_seller_context_covers_quote_payment_and_question(
        client, db_session, monkeypatch):
    """Every buyer-facing operation must resolve the same seller shop."""
    _patch_stripe(monkeypatch)
    reg, buyer_headers = await _register(client, "buyer-seller@x.com", "buyer-seller")
    buyer_tenant = reg["tenant_id"]
    seller_reg, _ = await _register(client, "seller-context@x.com", "seller-context")
    seller_tid = seller_reg["tenant_id"]
    await _mk_shop_catalog(db_session, seller_tid, [("Seller Context Item", 2000)])
    db_session.add(SellerShop(tenant_id=seller_tid, store_name="Context Shop",
                              store_slug="context-shop", status="active"))
    await db_session.commit()
    product = await db_session.scalar(select(Product).where(Product.tenant_id == seller_tid))

    quote = await client.get("/v1/shop/quote", params={
        "country": "US", "items": f"{product.id}:1", "shop": "context-shop"})
    assert quote.status_code == 200 and quote.json()["subtotal_cents"] == 2000
    methods = await client.get("/v1/shop/payment-methods", params={
        "country": "US", "currency": "USD", "shop": "context-shop"})
    assert methods.status_code == 200
    reviews = await client.get(
        f"/v1/shop/products/{product.id}/reviews",
        params={"shop": "context-shop"})
    assert reviews.status_code == 200
    qa = await client.get(f"/v1/shop/ugc/products/{product.id}/qa",
                          params={"shop": "context-shop"})
    assert qa.status_code == 200

    question = await client.post("/v1/shop/ugc/questions", headers=buyer_headers,
                                 json={"product_id": product.id,
                                       "shop": "context-shop",
                                       "question": "Does this ship this week?"})
    assert question.status_code == 200, question.text
    row = await db_session.get(ProductQuestion, question.json()["id"])
    assert row.tenant_id == seller_tid and row.user_id != seller_tid
    assert row.user_id and buyer_tenant != seller_tid


async def test_inactive_shop_not_visible(client, db_session):
    """申请中/冻结的店铺不可见也不可购。"""
    reg, _h = await _register(client, "seller3@x.com", "seller-3")
    stid = reg["tenant_id"]
    await _mk_shop_catalog(db_session, stid, [("Draft Item", 500)])
    db_session.add(SellerShop(tenant_id=stid, store_name="Draft Shop",
                              store_slug="draft-shop", status="apply"))
    await db_session.commit()
    r = await client.get("/v1/shop/products", params={"shop": "draft-shop"})
    assert r.status_code == 404
    r = await client.get("/v1/shop/products", params={"shop": stid})
    assert r.status_code == 404


async def test_shops_public_api(client, db_session):
    """/v1/shop/shops 列表与详情（免登录，含商品数），非 active 404。"""
    pt = await _platform_tenant(db_session)
    await _mk_shop_catalog(db_session, pt.id, [("Platform Item", 1000)])
    # 触发平台店铺惰性创建（SellerShop 行）
    await client.get("/v1/shop/products")
    reg, _h = await _register(client, "seller4@x.com", "seller-4")
    stid = reg["tenant_id"]
    await _mk_shop_catalog(db_session, stid, [("Seller A", 2000), ("Seller B", 3000)])
    db_session.add(SellerShop(tenant_id=stid, store_name="Seller Four",
                              store_slug="seller-four", status="active",
                              description="Four's store"))
    await db_session.commit()

    r = await client.get("/v1/shop/shops")
    assert r.status_code == 200
    shops = {s["store_slug"]: s for s in r.json()["shops"]}
    assert "seller-four" in shops
    assert shops["seller-four"]["product_count"] == 2
    assert shops["seller-four"]["tenant_id"] == stid

    # 详情
    r = await client.get("/v1/shop/shops/seller-four")
    assert r.status_code == 200
    d = r.json()["shop"]
    assert d["store_name"] == "Seller Four"
    assert d["product_count"] == 2

    # 非 active 店铺 404
    r = await client.get("/v1/shop/shops/ghost-shop")
    assert r.status_code == 404


async def test_shop_ssr_page(client, db_session):
    """店铺 SSR 页 /shop/{slug}：仅 active 可访问，含店铺名与商品。"""
    reg, _h = await _register(client, "seller5@x.com", "seller-5")
    stid = reg["tenant_id"]
    await _mk_shop_catalog(db_session, stid, [("SSR Item", 2000)])
    db_session.add(SellerShop(tenant_id=stid, store_name="SSR Shop",
                              store_slug="ssr-shop", status="active"))
    await db_session.commit()

    r = await client.get("/shop/ssr-shop")
    assert r.status_code == 200
    html = r.text
    assert "SSR Shop" in html
    assert "SSR Item" in html
    assert 'type="application/ld+json"' in html
    assert "ItemList" in html

    # 非 active → 404
    r = await client.get("/shop/ghost-shop")
    assert r.status_code == 404


async def test_erp_shop_profile(client, db_session):
    """ERP 店铺面板：未开店 → shop=None；开店 → 状态/前台链接/商品可见性。"""
    reg, h = await _register(client, "seller6@x.com", "seller-6")
    stid = reg["tenant_id"]

    # 未开店
    r = await client.get("/v1/erp/shop-profile", headers=h)
    assert r.status_code == 200
    body = r.json()
    assert body["shop"] is None
    assert body["frontend_visible"] is False

    # 开店（active）+ 商品
    await _mk_shop_catalog(db_session, stid, [("Shop Item", 2000)])
    db_session.add(SellerShop(tenant_id=stid, store_name="Profile Shop",
                              store_slug="profile-shop", status="active",
                              commission_rate_bps=500))
    await db_session.commit()

    r = await client.get("/v1/erp/shop-profile", headers=h)
    body = r.json()
    assert body["shop"]["store_name"] == "Profile Shop"
    assert body["shop"]["status"] == "active"
    assert body["product_total"] == 1 and body["product_active"] == 1
    assert body["frontend_visible"] is True
    assert body["storefront_url"].endswith("/shop/profile-shop")

    # 申请中 → 前台不可见
    reg2, h2 = await _register(client, "seller7@x.com", "seller-7")
    await _mk_shop_catalog(db_session, reg2["tenant_id"], [("Pending", 100)])
    db_session.add(SellerShop(tenant_id=reg2["tenant_id"], store_name="Pend",
                              store_slug="pend", status="apply"))
    await db_session.commit()
    r = await client.get("/v1/erp/shop-profile", headers=h2)
    body = r.json()
    assert body["frontend_visible"] is False
    assert body["hint"] == "入驻审核中"


async def test_erp_platform_shop_profile_is_not_an_onboarding_application(
        client, db_session):
    """自营经营者看到平台默认店铺，不能被引导去申请商家入驻。"""
    email = "self-operator@x.com"
    reg, _ = await _register(client, email, "operator-home")
    operator = await db_session.scalar(select(User).where(User.id == reg["user_id"]))
    platform = await _platform_tenant(db_session)
    db_session.add(TenantMember(tenant_id=platform.id, user_id=operator.id,
                                role="owner"))
    await _mk_shop_catalog(db_session, platform.id, [("Self operated item", 2000)])
    token = (await client.post("/v1/auth/login", json={
        "email": email, "password": "Str0ng!Passw0rd", "tenant_id": platform.id,
    })).json()["access_token"]

    response = await client.get("/v1/erp/shop-profile", headers={
        "Authorization": f"Bearer {token}",
    })
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["is_platform_shop"] is True
    assert body["shop"]["status"] == "active"
    assert body["shop"]["store_slug"] == "platform"
    assert body["frontend_visible"] is True
    assert body["product_active"] == 1


# ---------- 阶段 3：入驻审核（申请 → 审核 → 冻结/解冻） ----------
async def _platform_admin(client, db, email="boss-shop@x.com"):
    """造平台管理员（padm 在签发时写入 JWT，改标志后须重登）。"""
    from thor.domain.models import User
    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register",
                      json={**cred, "tenant_name": email.split("@")[0]})
    u = await db.scalar(select(User).where(User.email == email))
    u.is_platform_admin = True
    await db.commit()
    tok = (await client.post("/v1/auth/login",
                             json=cred)).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


async def test_shop_apply_approve_suspend_resume(client, db_session):
    """入驻全链路：申请→前台不可见→审核通过→可见→冻结→不可见→解冻。"""
    reg, h = await _register(client, "seller8@x.com", "seller-8")
    stid = reg["tenant_id"]
    await _mk_shop_catalog(db_session, stid, [("Apply Item", 3000)])

    assert (await client.get("/v1/erp/shop-profile",
                             headers=h)).json()["shop"] is None

    r = await client.post("/v1/erp/shop-apply", headers=h, json={
        "store_name": "Apply Store", "store_slug": "apply-store",
        "description": "工业件", "contact_email": "a@b.com"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "apply"

    # 审核中 → 前台一律不可见
    assert (await client.get("/v1/shop/shops/apply-store")).status_code == 404
    assert (await client.get("/v1/shop/products",
                             params={"shop": "apply-store"})).status_code == 404
    prof = (await client.get("/v1/erp/shop-profile", headers=h)).json()
    assert prof["frontend_visible"] is False and prof["hint"] == "入驻审核中"

    # 平台管理端：待审核列表可见
    ah = await _platform_admin(client, db_session)
    r = await client.get("/v1/platform/shops", headers=ah,
                         params={"status": "apply"})
    assert r.status_code == 200
    assert "apply-store" in [s["store_slug"] for s in r.json()["shops"]]

    # 审核通过 → 营业中，前台可见可购
    r = await client.post(f"/v1/platform/shops/{stid}/approve", headers=ah)
    assert r.status_code == 200 and r.json()["status"] == "active"
    r = await client.get("/v1/shop/shops/apply-store")
    assert r.status_code == 200 and r.json()["shop"]["product_count"] == 1
    r = await client.get("/v1/shop/products", params={"shop": "apply-store"})
    assert [p["name"] for p in r.json()["products"]] == ["Apply Item"]

    # 冻结 → 前台不可见
    assert (await client.post(f"/v1/platform/shops/{stid}/suspend",
                              headers=ah)).status_code == 200
    assert (await client.get("/v1/shop/shops/apply-store")).status_code == 404
    prof = (await client.get("/v1/erp/shop-profile", headers=h)).json()
    assert prof["frontend_visible"] is False and prof["hint"] == "店铺已冻结"

    # 解冻 → 恢复营业
    r = await client.post(f"/v1/platform/shops/{stid}/resume", headers=ah)
    assert r.status_code == 200 and r.json()["status"] == "active"
    assert (await client.get("/v1/shop/shops/apply-store")).status_code == 200


async def test_shop_apply_validation(client, db_session):
    """申请校验：slug 非法 400 / 占用 409 / 审核中可改 / active 后 409。"""
    reg, h = await _register(client, "seller9@x.com", "seller-9")
    stid = reg["tenant_id"]
    reg_o, _ho = await _register(client, "seller10@x.com", "seller-10")
    db_session.add(SellerShop(tenant_id=reg_o["tenant_id"],
                              store_name="Taken", store_slug="taken-slug",
                              status="active"))
    await db_session.commit()

    r = await client.post("/v1/erp/shop-apply", headers=h,
                          json={"store_name": "X Store", "store_slug": "AB"})
    assert r.status_code == 400

    r = await client.post("/v1/erp/shop-apply", headers=h,
                          json={"store_name": "Dup", "store_slug": "taken-slug"})
    assert r.status_code == 409

    # 首次申请 → 审核中可重复提交（更新资料）
    for name in ("Mine", "Mine 2"):
        r = await client.post("/v1/erp/shop-apply", headers=h,
                              json={"store_name": name,
                                    "store_slug": "mine-slug"})
        assert r.status_code == 200, r.text
    prof = (await client.get("/v1/erp/shop-profile", headers=h)).json()
    assert prof["shop"]["store_name"] == "Mine 2"

    # 已开店 → 不可重复申请
    ah = await _platform_admin(client, db_session, "boss-shop2@x.com")
    await client.post(f"/v1/platform/shops/{stid}/approve", headers=ah)
    r = await client.post("/v1/erp/shop-apply", headers=h,
                          json={"store_name": "Mine 3",
                                "store_slug": "mine-slug"})
    assert r.status_code == 409


async def test_admin_shop_rate_reject_and_platform_guard(client, db_session):
    """管理端：改抽成生效 / 平台默认店铺受保护 / 拒绝软删留痕可重新申请。"""
    ah = await _platform_admin(client, db_session, "boss-shop3@x.com")
    reg, h = await _register(client, "seller11@x.com", "seller-11")
    stid = reg["tenant_id"]
    await client.post("/v1/erp/shop-apply", headers=h,
                      json={"store_name": "Rate Store",
                            "store_slug": "rate-store"})

    # 非管理员不可访问
    assert (await client.get("/v1/platform/shops", headers=h)).status_code == 403

    r = await client.put(f"/v1/platform/shops/{stid}", headers=ah,
                         json={"commission_rate_bps": 800,
                               "description": "d", "contact_email": "c@d.com"})
    assert r.status_code == 200
    await client.post(f"/v1/platform/shops/{stid}/approve", headers=ah)
    prof = (await client.get("/v1/erp/shop-profile", headers=h)).json()
    assert prof["shop"]["commission_rate_bps"] == 800

    # 平台默认店铺：不可改、不可冻结
    await client.get("/v1/shop/products")     # 触发惰性创建
    pt = await _platform_tenant(db_session)
    assert (await client.put(f"/v1/platform/shops/{pt.id}", headers=ah,
                             json={"store_name": "Hack"})).status_code == 400
    assert (await client.post(f"/v1/platform/shops/{pt.id}/suspend",
                              headers=ah)).status_code == 400

    # 营业中不可拒绝；申请中拒绝 → 软删：状态置 rejected 保留记录，可重新申请
    assert (await client.post(f"/v1/platform/shops/{stid}/reject",
                              headers=ah)).status_code == 409
    reg2, h2 = await _register(client, "seller12@x.com", "seller-12")
    await client.post("/v1/erp/shop-apply", headers=h2,
                      json={"store_name": "Rej", "store_slug": "rej-store"})
    r = await client.post(f"/v1/platform/shops/{reg2['tenant_id']}/reject",
                          headers=ah)
    assert r.status_code == 200
    prof = (await client.get("/v1/erp/shop-profile", headers=h2)).json()
    assert prof["shop"]["status"] == "rejected"
    assert prof["hint"] == "入驻被拒绝，可重新申请"
    # 被拒店铺也可由平台直接通过开店（纠正误拒）
    r = await client.post(f"/v1/platform/shops/{reg2['tenant_id']}/approve",
                          headers=ah)
    assert r.status_code == 200 and r.json()["status"] == "active"


# ---------- 阶段 4：分账结算（计提 / 退款冲回 / 提现） ----------
async def _paid_seller_order(client, db_session, monkeypatch, tenant_id,
                             email, rate_bps=1000, slug=None, price=10000):
    """造一个「商家店铺 active + 商品 + 已支付订单」的完整场景。"""
    from MAPstore.services.shop_order.api import confirm_shop_order
    _patch_stripe(monkeypatch)
    await _mk_shop_catalog(db_session, tenant_id, [("Settle Item", price)])
    db_session.add(SellerShop(tenant_id=tenant_id, store_name="Settle Shop",
                              store_slug=slug or "settle-shop",
                              status="active", commission_rate_bps=rate_bps))
    await db_session.commit()
    pid = (await db_session.scalars(select(Product).where(
        Product.tenant_id == tenant_id))).first().id
    r = await client.post("/v1/shop/orders", json={
        "product_id": pid, "qty": 1, "address": ADDR,
        "guest_email": email, "shop": slug or "settle-shop"})
    assert r.status_code == 200, r.text
    order_no = r.json()["order_no"]
    assert await confirm_shop_order(db_session, order_no, "pi_settle")
    await db_session.commit()
    return order_no


async def test_settlement_accrual_on_paid(client, db_session, monkeypatch):
    """支付成功 → 销售额入账 + 抽成出账；卖家归属写入订单；重复回调幂等。"""
    from MAPstore.backend.domain.commerce_order_models import SellerLedgerEntry
    from MAPstore.services.shop_order.api import confirm_shop_order
    reg, h = await _register(client, "seller13@x.com", "seller-13")
    stid = reg["tenant_id"]
    order_no = await _paid_seller_order(client, db_session, monkeypatch, stid,
                                        "buyer13@x.com", rate_bps=1000)

    order = await db_session.scalar(select(Order).where(
        Order.order_no == order_no))
    assert order.seller_tenant_id == stid and order.status == "paid"

    # 台账：+10000 销售，-1000 抽成（10%）
    entries = {e.entry_type: e.amount_cents for e in (await db_session.scalars(
        select(SellerLedgerEntry).where(
            SellerLedgerEntry.tenant_id == stid))).all()}
    assert entries["sale"] == 10000
    assert entries["commission"] == -1000

    # ERP 结算总览
    r = await client.get("/v1/erp/settlement", headers=h)
    assert r.status_code == 200
    body = r.json()
    assert body["balance_cents"] == 9000
    assert body["sales_cents"] == 10000 and body["commission_cents"] == 1000
    assert body["commission_rate_bps"] == 1000
    assert len(body["recent"]) == 2

    # 重复支付回调 → 不重复计提
    await confirm_shop_order(db_session, order_no, "pi_settle")
    await db_session.commit()
    r = await client.get("/v1/erp/settlement", headers=h)
    assert r.json()["balance_cents"] == 9000


async def test_settlement_refund_reversal(client, db_session, monkeypatch):
    """整单退款 → 冲回销售额并返还抽成，余额归零。"""
    from MAPstore.backend.platform_services.shop_settlement import accrue_order_refund
    reg, h = await _register(client, "seller14@x.com", "seller-14")
    stid = reg["tenant_id"]
    order_no = await _paid_seller_order(client, db_session, monkeypatch, stid,
                                        "buyer14@x.com", rate_bps=1000,
                                        slug="refund-shop")
    order = await db_session.scalar(select(Order).where(
        Order.order_no == order_no))

    await accrue_order_refund(db_session, order, order.total_cents,
                              event_key=str(order.total_cents))
    await db_session.commit()

    body = (await client.get("/v1/erp/settlement", headers=h)).json()
    assert body["balance_cents"] == 0
    assert body["refund_cents"] == 10000
    assert body["commission_refund_cents"] == 1000

    # 同一笔退款重复冲回 → 幂等
    await accrue_order_refund(db_session, order, order.total_cents,
                              event_key=str(order.total_cents))
    await db_session.commit()
    assert (await client.get("/v1/erp/settlement",
                             headers=h)).json()["balance_cents"] == 0


async def test_payout_request_and_settle(client, db_session, monkeypatch):
    """提现：超额 400 → 申请冻结 → 平台打款 / 驳回退回。"""
    reg, h = await _register(client, "seller15@x.com", "seller-15")
    stid = reg["tenant_id"]
    await _paid_seller_order(client, db_session, monkeypatch, stid,
                             "buyer15@x.com", rate_bps=2000,
                             slug="payout-shop")   # 余额 8000
    assert (await client.get("/v1/erp/settlement",
                             headers=h)).json()["balance_cents"] == 8000

    # 超额提现被拒
    r = await client.post("/v1/erp/payouts", headers=h,
                          json={"amount_cents": 9000})
    assert r.status_code == 400

    # 申请 5000 → 余额冻结为 3000
    r = await client.post("/v1/erp/payouts", headers=h, json={
        "amount_cents": 5000, "method": "bank",
        "account_info": "HK****1234", "note": "首次提现"})
    assert r.status_code == 200
    pid = r.json()["payout"]["id"]
    body = (await client.get("/v1/erp/settlement", headers=h)).json()
    assert body["balance_cents"] == 3000
    assert body["payout_pending_cents"] == 5000

    # 平台侧可见并打款
    ah = await _platform_admin(client, db_session, "boss-payout@x.com")
    r = await client.get("/v1/platform/payouts", headers=ah,
                         params={"status": "requested"})
    assert r.status_code == 200
    assert pid in [p["id"] for p in r.json()["payouts"]]
    assert r.json()["payouts"][0]["store_name"] == "Settle Shop"

    r = await client.post(f"/v1/platform/payouts/{pid}/settle", headers=ah,
                          json={"approve": True, "admin_note": "已电汇"})
    assert r.status_code == 200 and r.json()["payout"]["status"] == "paid"
    body = (await client.get("/v1/erp/settlement", headers=h)).json()
    assert body["balance_cents"] == 3000        # 已出账，不再退回
    assert body["payout_paid_cents"] == 5000

    # 重复处理 → 409
    assert (await client.post(f"/v1/platform/payouts/{pid}/settle",
                              headers=ah, json={"approve": True})
            ).status_code == 409

    # 再申请 3000 后驳回 → 冻结金额退回
    r = await client.post("/v1/erp/payouts", headers=h,
                          json={"amount_cents": 3000})
    pid2 = r.json()["payout"]["id"]
    assert (await client.get("/v1/erp/settlement",
                             headers=h)).json()["balance_cents"] == 0
    r = await client.post(f"/v1/platform/payouts/{pid2}/settle", headers=ah,
                          json={"approve": False, "admin_note": "账户信息不符"})
    assert r.status_code == 200 and r.json()["payout"]["status"] == "rejected"
    assert (await client.get("/v1/erp/settlement",
                             headers=h)).json()["balance_cents"] == 3000

    # 平台侧单商家结算总览
    r = await client.get(f"/v1/platform/shops/{stid}/settlement", headers=ah)
    assert r.status_code == 200 and r.json()["balance_cents"] == 3000


async def test_platform_self_operated_not_settled(client, db_session,
                                                  monkeypatch):
    """平台自营订单不进商家台账（避免自我结算噪音）。"""
    from MAPstore.backend.domain.commerce_order_models import SellerLedgerEntry
    from MAPstore.services.shop_order.api import confirm_shop_order
    _patch_stripe(monkeypatch)
    pt = await _platform_tenant(db_session)
    await _mk_shop_catalog(db_session, pt.id, [("Self Item", 5000)])
    await client.get("/v1/shop/products")        # 惰性建平台店铺
    pid = (await db_session.scalars(select(Product).where(
        Product.tenant_id == pt.id))).first().id
    r = await client.post("/v1/shop/orders", json={
        "product_id": pid, "qty": 1, "address": ADDR,
        "guest_email": "buyer16@x.com"})
    assert r.status_code == 200
    await confirm_shop_order(db_session, r.json()["order_no"], "pi_s")
    await db_session.commit()
    n = len((await db_session.scalars(select(SellerLedgerEntry).where(
        SellerLedgerEntry.tenant_id == pt.id))).all())
    assert n == 0
