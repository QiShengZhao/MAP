"""买家前台内容与营销闭环：商品筛选排序 / 合集 / 晒单流 / 品牌志 /
订阅 / 推荐有礼 / 心愿单 / 联系表单，以及平台管理端的内容运营面。

这批接口是 React 商城前台（/store/）的数据来源，缺一个页面就空一块。
"""
from contextlib import asynccontextmanager

import pytest
from sqlalchemy import select

from thor.domain.models import Tenant, User, PLATFORM_TENANT_SLUG
from MAPstore.backend.domain.catalog_models import Product, ProductReview, ProductVariant, ShopBlogPost, ShopNewsletterSubscriber, ShopReferral, ShopWishlistItem
from MAPstore.backend.domain.content_product_models import ShopBlogProductLink
from MAPstore.backend.domain.commerce_order_models import Order, OrderItem, ShippingZone
from MAPstore.backend.domain.support_models import SupportTicket

pytestmark = pytest.mark.asyncio

ADDR = {"name": "John", "phone": "1", "country": "US", "state": "CA",
        "city": "LA", "line1": "1 Main St", "zip": "90001"}


async def _register(client, email, tenant):
    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register",
                      json={**cred, "tenant_name": tenant})
    tok = (await client.post("/v1/auth/login",
                             json=cred)).json()["access_token"]
    return cred, {"Authorization": f"Bearer {tok}"}


async def _make_admin(client, db_session, email="content-boss@x.com"):
    cred, _ = await _register(client, email, "content-boss")
    u = await db_session.scalar(select(User).where(
        User.email == cred["email"]))
    u.is_platform_admin = True
    await db_session.commit()
    tok = (await client.post("/v1/auth/login",
                             json=cred)).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


async def _platform_tenant(db_session):
    pt = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    if not pt:
        pt = Tenant(name="平台自营", slug=PLATFORM_TENANT_SLUG,
                    plan="enterprise")
        db_session.add(pt)
        await db_session.commit()
    return pt


async def _catalog(db_session):
    """三件商品：促销款（有划线价）、套装（打了 kits 标签）、普通款。"""
    pt = await _platform_tenant(db_session)
    zone = ShippingZone(tenant_id=pt.id, name="NA", countries=["US"],
                        base_fee_cents=500)
    db_session.add(zone)
    sale = Product(tenant_id=pt.id, name="Blue Vase", description="Porcelain",
                   price_cents=8000, compare_at_price_cents=12000, stock=5,
                   zone_id=zone.id, payment_provider="stripe")
    kit = Product(tenant_id=pt.id, name="Tea Kit", description="Gift set",
                  price_cents=15000, stock=3, tags=["kits", "new"],
                  zone_id=zone.id, payment_provider="stripe")
    plain = Product(tenant_id=pt.id, name="Rice Bowl", description="Daily use",
                    price_cents=2000, stock=20, zone_id=zone.id,
                    payment_provider="stripe")
    db_session.add_all([sale, kit, plain])
    await db_session.commit()
    return pt, {"sale": sale, "kit": kit, "plain": plain}


# ==========================================================================
# 商品筛选与排序
# ==========================================================================
async def test_products_search_sort_and_filters(client, db_session):
    pt, p = await _catalog(db_session)

    # 关键字搜索命中名称
    r = await client.get("/v1/shop/products", params={"q": "vase"})
    assert r.status_code == 200
    names = [x["name"] for x in r.json()["products"]]
    assert names == ["Blue Vase"]

    # 关键字也搜描述
    r = await client.get("/v1/shop/products", params={"q": "gift"})
    assert [x["name"] for x in r.json()["products"]] == ["Tea Kit"]

    # 价格升序
    r = await client.get("/v1/shop/products", params={"sort": "price_asc"})
    prices = [x["price_cents"] for x in r.json()["products"]]
    assert prices == sorted(prices)

    # 促销筛选：只有划线价高于售价的才算
    r = await client.get("/v1/shop/products", params={"on_sale": "true"})
    assert [x["name"] for x in r.json()["products"]] == ["Blue Vase"]

    # 标签筛选
    r = await client.get("/v1/shop/products", params={"collection": "kits"})
    assert [x["name"] for x in r.json()["products"]] == ["Tea Kit"]

    # limit 是 page_size 的别名
    r = await client.get("/v1/shop/products", params={"limit": 1})
    body = r.json()
    assert len(body["products"]) == 1 and body["total"] == 3


async def test_products_expose_compare_at_price_and_tags(client, db_session):
    """划线价与标签必须出现在公开视图里，否则前台无法展示折扣与合集。"""
    pt, p = await _catalog(db_session)
    r = await client.get(f"/v1/shop/products/{p['sale'].id}")
    assert r.json()["compare_at_price_cents"] == 12000
    r = await client.get(f"/v1/shop/products/{p['kit'].id}")
    assert r.json()["tags"] == ["kits", "new"]


async def test_tag_filter_does_not_prefix_match(client, db_session):
    """标签匹配必须是整词：kits 不能命中 kits-pro，否则合集会串货。"""
    pt = await _platform_tenant(db_session)
    db_session.add(Product(tenant_id=pt.id, name="Pro Kit", price_cents=100,
                           stock=1, tags=["kits-pro"]))
    await db_session.commit()
    r = await client.get("/v1/shop/products", params={"collection": "kits"})
    assert r.json()["products"] == []


# ==========================================================================
# 合集
# ==========================================================================
async def test_collections_computed_and_tagged(client, db_session):
    pt, p = await _catalog(db_session)

    r = await client.get("/v1/shop/collections/sale")
    assert r.status_code == 200
    assert [x["name"] for x in r.json()["products"]] == ["Blue Vase"]

    r = await client.get("/v1/shop/collections/kits")
    assert [x["name"] for x in r.json()["products"]] == ["Tea Kit"]

    r = await client.get("/v1/shop/collections/all")
    assert r.json()["total"] == 3

    # 未知 handle 返回空合集而不是 404：前端路由写死，404 会整页报错
    r = await client.get("/v1/shop/collections/nonexistent-handle")
    assert r.status_code == 200
    assert r.json()["products"] == []


# ==========================================================================
# 全站晒单流
# ==========================================================================
async def test_all_reviews_only_published_and_own_shop(client, db_session):
    pt, p = await _catalog(db_session)
    other = Tenant(name="别家店", slug="other-shop", plan="free")
    db_session.add(other)
    await db_session.flush()
    foreign = Product(tenant_id=other.id, name="Foreign Cup", price_cents=100,
                      stock=1)
    db_session.add(foreign)
    await db_session.flush()
    db_session.add_all([
        ProductReview(tenant_id=pt.id, product_id=p["sale"].id, user_id="u1",
                      order_id="o1", order_item_id="i1", rating=5,
                      body="Lovely", display_name="Ann", status="published"),
        ProductReview(tenant_id=pt.id, product_id=p["plain"].id, user_id="u2",
                      order_id="o2", order_item_id="i2", rating=3,
                      body="Pending one", status="pending"),
        ProductReview(tenant_id=other.id, product_id=foreign.id, user_id="u3",
                      order_id="o3", order_item_id="i3", rating=5,
                      body="Other shop", status="published"),
    ])
    await db_session.commit()

    r = await client.get("/v1/shop/reviews")
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 1
    row = body["reviews"][0]
    assert row["body"] == "Lovely"
    assert row["display_name"] == "Ann"
    # 晒单墙要展示商品，因此带上商品名
    assert row["product_name"] == "Blue Vase"

    # 评分下限过滤
    assert (await client.get("/v1/shop/reviews",
                             params={"min_rating": 5})).json()["total"] == 1
    ProductReview  # 保持导入被使用（上面已用）


# ==========================================================================
# 品牌志 / 博客
# ==========================================================================
async def test_blog_hides_drafts_and_returns_body(client, db_session):
    pt = await _platform_tenant(db_session)
    from datetime import datetime
    db_session.add_all([
        ShopBlogPost(tenant_id=pt.id, slug="kiln", title="Inside the kiln",
                     excerpt="How we fire", body="Full text here",
                     tag="craft", status="published",
                     published_at=datetime(2026, 8, 1)),
        ShopBlogPost(tenant_id=pt.id, slug="secret", title="Not ready",
                     status="draft"),
    ])
    await db_session.commit()

    r = await client.get("/v1/shop/blog")
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 1
    assert body["posts"][0]["slug"] == "kiln"
    assert "body" not in body["posts"][0]   # 列表不带正文，省流量

    r = await client.get("/v1/shop/blog/kiln")
    assert r.json()["body"] == "Full text here"

    # 草稿对前台不可见
    assert (await client.get("/v1/shop/blog/secret")).status_code == 404
    assert (await client.get("/v1/shop/blog/nope")).status_code == 404


async def test_blog_tag_filter(client, db_session):
    pt = await _platform_tenant(db_session)
    from datetime import datetime
    db_session.add_all([
        ShopBlogPost(tenant_id=pt.id, slug="a", title="A", tag="craft",
                     status="published", published_at=datetime(2026, 8, 1)),
        ShopBlogPost(tenant_id=pt.id, slug="b", title="B", tag="travel",
                     status="published", published_at=datetime(2026, 8, 2)),
    ])
    await db_session.commit()
    r = await client.get("/v1/shop/blog", params={"tag": "travel"})
    assert [p["slug"] for p in r.json()["posts"]] == ["b"]


async def test_blog_product_links_validate_exact_sku_and_reflect_live_stock(
        client, db_session, monkeypatch):
    """Content stores only identity refs; every read recomputes current facts."""
    pt = await _platform_tenant(db_session)
    product = Product(tenant_id=pt.id, name="Guide kettle", price_cents=5000,
                      stock=0, active=True)
    db_session.add(product)
    await db_session.flush()
    sku = ProductVariant(tenant_id=pt.id, product_id=product.id, sku="KETTLE-RED",
                         price_cents=5200, stock=2, active=True)
    other_sku = ProductVariant(tenant_id=pt.id, product_id=product.id,
                               sku="KETTLE-BLUE", price_cents=4900,
                               stock=5, active=True)
    post = ShopBlogPost(tenant_id=pt.id, slug="kettle-guide", title="Kettle guide",
                        status="published")
    db_session.add_all([sku, other_sku, post])
    await db_session.commit()

    from MAPstore.services.shop_catalog import content_products_api as content_api
    async def active_sellers(_db):
        return [{"tenant_id": pt.id, "store_slug": "approved-kettles",
                 "store_name": "Approved Kettles", "status": "active"}]
    monkeypatch.setattr(content_api.platform_client, "list_active_seller_shops", active_sellers)

    from httpx import ASGITransport, AsyncClient
    from MAPstore.services.shop_catalog.main import app as catalog_app
    async def owner_db():
        yield db_session
    catalog_app.dependency_overrides[content_api.get_db] = owner_db
    headers = {"X-Internal-Token": "internal-secret", "X-Platform-Tenant-ID": pt.id}
    try:
        async with AsyncClient(transport=ASGITransport(app=catalog_app), base_url="http://catalog") as catalog:
            saved = await catalog.put(f"/internal/platform-admin/shop/blog/{post.id}/products",
                                      headers=headers, json={"refs": [{
                                          "merchant_tenant_id": pt.id,
                                          "product_id": product.id,
                                          "variant_id": sku.id,
                                      }]})
            assert saved.status_code == 200, saved.text
            # Replacing the exact same set must not trip the table's unique
            # constraint after old rows are removed.
            repeated = await catalog.put(
                f"/internal/platform-admin/shop/blog/{post.id}/products",
                headers=headers, json={"refs": [{
                    "merchant_tenant_id": pt.id,
                    "product_id": product.id,
                    "variant_id": sku.id,
                }]})
            assert repeated.status_code == 200, repeated.text
            rejected = await catalog.put(f"/internal/platform-admin/shop/blog/{post.id}/products",
                                         headers=headers, json={"refs": [{
                                             "merchant_tenant_id": "wrong-merchant",
                                             "product_id": product.id,
                                             "variant_id": sku.id,
                                         }]})
            assert rejected.status_code == 422

            scope_depth = 0
            original_pricing = content_api.resolve_product_pricing

            @asynccontextmanager
            async def scoped(*_args, **_kwargs):
                nonlocal scope_depth
                scope_depth += 1
                try:
                    yield
                finally:
                    scope_depth -= 1

            async def pricing_while_scoped(*args, **kwargs):
                assert scope_depth > 0
                return await original_pricing(*args, **kwargs)

            monkeypatch.setattr(content_api, "public_catalog_scope", scoped)
            monkeypatch.setattr(content_api, "resolve_product_pricing", pricing_while_scoped)
            response = await catalog.get("/v1/shop/blog/kettle-guide/products")
            assert response.status_code == 200
            item = response.json()["products"][0]
            assert item["availability"] == "available"
            assert item["seller"]["store_slug"] == "approved-kettles"
            assert item["selected_variant"]["sku"] == "KETTLE-RED"
            assert item["price_cents"] == 5200
            assert item["stock"] == 2

            sku.stock = 0
            await db_session.commit()
            response = await catalog.get("/v1/shop/blog/kettle-guide/products")
            item = response.json()["products"][0]
            assert item["availability"] == "out_of_stock"
            assert item["purchasable"] is False
            assert "price_cents" not in item
            assert "stock" not in item
            assert "selected_variant" in item
            assert "price_cents" not in item["selected_variant"]
            assert "stock" not in item["selected_variant"]
    finally:
        catalog_app.dependency_overrides.pop(content_api.get_db, None)

    linked = list((await db_session.scalars(select(ShopBlogProductLink).where(
        ShopBlogProductLink.post_id == post.id))).all())
    assert [(link.product_id, link.variant_id) for link in linked] == [(product.id, sku.id)]


# ==========================================================================
# 订阅 / 推荐有礼
# ==========================================================================
async def test_newsletter_subscribe_is_idempotent_and_reactivates(
        client, db_session):
    await _platform_tenant(db_session)
    r = await client.post("/v1/shop/newsletter/subscribe",
                          json={"email": "Buyer@Example.com", "lang": "ja"})
    assert r.status_code == 200 and r.json()["ok"] is True

    # 重复订阅不报错也不新建行
    assert (await client.post("/v1/shop/newsletter/subscribe",
                              json={"email": "buyer@example.com"})
            ).status_code == 200
    rows = (await db_session.scalars(
        select(ShopNewsletterSubscriber))).all()
    assert len(rows) == 1
    assert rows[0].email == "buyer@example.com"   # 邮箱统一小写

    # 退订后再次订阅应重新激活，而不是被唯一约束挡住
    rows[0].status = "unsubscribed"
    await db_session.commit()
    await client.post("/v1/shop/newsletter/subscribe",
                      json={"email": "buyer@example.com"})
    await db_session.refresh(rows[0])
    assert rows[0].status == "subscribed"


async def test_newsletter_rejects_invalid_email(client, db_session):
    await _platform_tenant(db_session)
    r = await client.post("/v1/shop/newsletter/subscribe",
                          json={"email": "not-an-email"})
    assert r.status_code == 422


async def test_referral_code_is_stable_per_inviter(client, db_session):
    await _platform_tenant(db_session)
    a = await client.post("/v1/shop/referrals",
                          json={"email": "me@x.com", "friend_email": "f1@x.com"})
    b = await client.post("/v1/shop/referrals",
                          json={"email": "me@x.com", "friend_email": "f2@x.com"})
    assert a.status_code == 200 and b.status_code == 200
    # 同一个邀请人反复邀请拿到同一个码，已分享出去的链接不失效
    assert a.json()["code"] == b.json()["code"]
    assert len((await db_session.scalars(select(ShopReferral))).all()) == 2


async def test_referral_rejects_self_invite(client, db_session):
    await _platform_tenant(db_session)
    r = await client.post("/v1/shop/referrals",
                          json={"email": "me@x.com", "friend_email": "ME@x.com"})
    assert r.status_code == 400


# ==========================================================================
# 心愿单
# ==========================================================================
async def test_wishlist_requires_login(client, db_session):
    await _catalog(db_session)
    assert (await client.get("/v1/shop/wishlist")).status_code == 401


async def test_wishlist_add_list_remove(client, db_session):
    pt, p = await _catalog(db_session)
    _, headers = await _register(client, "wisher@x.com", "wisher")

    # 加入（幂等）
    for _ in range(2):
        r = await client.post("/v1/shop/wishlist", headers=headers,
                              json={"product_id": p["sale"].id})
        assert r.status_code == 200
    assert len((await db_session.scalars(select(ShopWishlistItem))).all()) == 1

    # 列表直接带商品卡片，前台一次请求渲染完整页面
    r = await client.get("/v1/shop/wishlist", headers=headers)
    body = r.json()
    assert body["product_ids"] == [p["sale"].id]
    assert [x["name"] for x in body["products"]] == ["Blue Vase"]

    # 移除（幂等）
    for _ in range(2):
        r = await client.delete(f"/v1/shop/wishlist/{p['sale'].id}",
                                headers=headers)
        assert r.status_code == 200
    assert (await client.get("/v1/shop/wishlist",
                             headers=headers)).json()["product_ids"] == []


async def test_wishlist_rejects_unknown_product(client, db_session):
    await _catalog(db_session)
    _, headers = await _register(client, "wisher2@x.com", "wisher2")
    r = await client.post("/v1/shop/wishlist", headers=headers,
                          json={"product_id": "no-such-product"})
    assert r.status_code == 404


async def test_wishlist_is_per_user(client, db_session):
    """一个人的收藏不能出现在另一个人的心愿单里。"""
    pt, p = await _catalog(db_session)
    _, h1 = await _register(client, "u1@x.com", "u1shop")
    _, h2 = await _register(client, "u2@x.com", "u2shop")
    await client.post("/v1/shop/wishlist", headers=h1,
                      json={"product_id": p["sale"].id})
    assert (await client.get("/v1/shop/wishlist",
                             headers=h2)).json()["product_ids"] == []


async def test_wishlist_hides_inactive_products_without_deleting(
        client, db_session):
    """商品下架只从展示里消失，收藏记录保留——下架可能只是暂时的。"""
    pt, p = await _catalog(db_session)
    _, headers = await _register(client, "wisher3@x.com", "wisher3")
    await client.post("/v1/shop/wishlist", headers=headers,
                      json={"product_id": p["sale"].id})
    p["sale"].active = False
    await db_session.commit()

    body = (await client.get("/v1/shop/wishlist", headers=headers)).json()
    assert body["products"] == []
    assert body["product_ids"] == [p["sale"].id]
    assert len((await db_session.scalars(select(ShopWishlistItem))).all()) == 1


# ==========================================================================
# 联系表单
# ==========================================================================
async def test_contact_creates_support_ticket(client, db_session):
    await _platform_tenant(db_session)
    r = await client.post("/v1/shop/contact", json={
        "name": "Ada", "email": "ada@x.com", "message": "Do you ship to NZ?"})
    assert r.status_code == 200
    assert r.json()["ok"] is True

    ticket = await db_session.get(SupportTicket, r.json()["ticket_id"])
    assert ticket is not None
    assert ticket.order_id is None          # 售前咨询没有订单
    assert ticket.guest_email == "ada@x.com"
    assert ticket.status == "open"


async def test_contact_rate_limits_per_email(client, db_session):
    """同一邮箱未关闭咨询有上限，否则表单会被脚本刷爆工单台。"""
    await _platform_tenant(db_session)
    payload = {"email": "spammer@x.com", "message": "hi"}
    for _ in range(5):
        assert (await client.post("/v1/shop/contact",
                                  json=payload)).status_code == 200
    assert (await client.post("/v1/shop/contact",
                              json=payload)).status_code == 429


# ==========================================================================
# 评价写入仍受「已购才能评」约束（前台按此决定是否展示入口）
# ==========================================================================
async def test_review_write_still_requires_delivered_order(client, db_session):
    pt, p = await _catalog(db_session)
    _, headers = await _register(client, "reviewer@x.com", "reviewer")
    # 没买过就评：订单行不存在 → 404
    r = await client.post("/v1/shop/reviews", headers=headers,
                          json={"order_item_id": "ghost-item", "rating": 5})
    assert r.status_code == 404
    # 待评价清单此时为空
    r = await client.get("/v1/shop/reviewable", headers=headers)
    assert r.status_code == 200 and r.json()["items"] == []


# ==========================================================================
# 平台管理端：内容运营
# ==========================================================================
async def test_admin_blog_crud_and_publish_timestamp(client, db_session):
    await _platform_tenant(db_session)
    headers = await _make_admin(client, db_session)

    # 建草稿：不落发布时间
    r = await client.post("/v1/platform/shop/blog", headers=headers, json={
        "slug": "kiln-notes", "title": "Kiln notes", "excerpt": "e",
        "body": "b", "status": "draft"})
    assert r.status_code == 200, r.text
    post = r.json()
    assert post["published_at"] is None

    # 草稿对前台不可见
    assert (await client.get("/v1/shop/blog")).json()["total"] == 0

    # 发布：补时间戳，前台可见
    r = await client.put(f"/v1/platform/shop/blog/{post['id']}",
                         headers=headers, json={
                             "slug": "kiln-notes", "title": "Kiln notes",
                             "excerpt": "e", "body": "b",
                             "status": "published"})
    assert r.status_code == 200
    first_published = r.json()["published_at"]
    assert first_published is not None
    assert (await client.get("/v1/shop/blog")).json()["total"] == 1

    # 再次编辑不刷新发布时间，否则老文章会被顶到列表最前
    r = await client.put(f"/v1/platform/shop/blog/{post['id']}",
                         headers=headers, json={
                             "slug": "kiln-notes", "title": "Kiln notes v2",
                             "excerpt": "e", "body": "b2",
                             "status": "published"})
    assert r.json()["published_at"] == first_published

    # slug 冲突
    r = await client.post("/v1/platform/shop/blog", headers=headers, json={
        "slug": "kiln-notes", "title": "Dup"})
    assert r.status_code == 409

    # 列表含草稿视角 + 删除
    assert len((await client.get("/v1/platform/shop/blog",
                                 headers=headers)).json()["posts"]) == 1
    assert (await client.delete(f"/v1/platform/shop/blog/{post['id']}",
                                headers=headers)).status_code == 200
    assert (await client.get("/v1/shop/blog")).json()["total"] == 0


async def test_admin_blog_requires_platform_admin(client, db_session):
    await _platform_tenant(db_session)
    _, headers = await _register(client, "nobody@x.com", "nobody")
    r = await client.get("/v1/platform/shop/blog", headers=headers)
    assert r.status_code in (401, 403)


async def test_admin_sees_newsletter_and_referrals(client, db_session):
    await _platform_tenant(db_session)
    headers = await _make_admin(client, db_session, "lists@x.com")
    await client.post("/v1/shop/newsletter/subscribe",
                      json={"email": "sub@x.com"})
    await client.post("/v1/shop/referrals",
                      json={"email": "a@x.com", "friend_email": "b@x.com"})

    r = await client.get("/v1/platform/shop/newsletter", headers=headers)
    assert r.status_code == 200 and r.json()["total"] == 1
    r = await client.get("/v1/platform/shop/referrals", headers=headers)
    assert r.status_code == 200 and r.json()["total"] == 1


async def test_admin_can_set_compare_at_price_and_tags(client, db_session):
    """运营要能在管理端维护划线价与合集标签，否则前台的促销位没法配。"""
    await _platform_tenant(db_session)
    headers = await _make_admin(client, db_session, "pricing@x.com")
    r = await client.post("/v1/platform/products", headers=headers, json={
        "name": "Gift Set", "price_cents": 9900,
        "compare_at_price_cents": 12900, "tags": ["kits"], "stock": 4,
        "category_id": "c1"})
    assert r.status_code == 200, r.text
    assert r.json()["compare_at_price_cents"] == 12900
    assert r.json()["tags"] == ["kits"]
    # 前台合集立刻取到货
    assert [x["name"] for x in (await client.get(
        "/v1/shop/collections/kits")).json()["products"]] == ["Gift Set"]
    Order, OrderItem  # 保持导入（下单相关用例在 test_shop_catalog）
