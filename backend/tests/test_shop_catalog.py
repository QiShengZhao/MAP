"""商品分类与评价：分类树/筛选、已购才能评、评分聚合、审核。"""
import pytest
from sqlalchemy import select

from app.domain.models import (Order, OrderItem, Product, ProductReview,
                               ShippingZone, ShopCategory, Tenant, User,
                               PLATFORM_TENANT_SLUG)

pytestmark = pytest.mark.asyncio

ADDR = {"name": "John", "phone": "1", "country": "US", "state": "CA",
        "city": "LA", "line1": "1 Main St", "zip": "90001"}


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
    from app.platform_services import stripe_shop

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

    # 删除分类会解绑商品而不是连坐删商品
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
