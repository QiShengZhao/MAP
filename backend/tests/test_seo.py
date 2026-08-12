"""SEO 基础配置测试：robots.txt / sitemap.xml / 商品详情 SSR 页 / JSON-LD。"""
import asyncio
import json
import re
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.routes_seo import router
from app.domain.models import (
    PLATFORM_TENANT_SLUG, Base, Product, ProductReview, ProductVariant,
    ShopCategory, Tenant,
)

ROBOTS = Path(__file__).parent.parent / "app" / "static" / "robots.txt"
AI_BOTS = ["GPTBot", "OAI-SearchBot", "ClaudeBot", "PerplexityBot",
           "Google-Extended", "anthropic-ai", "CCBot", "Bytespider"]


def _ld_blocks(html: str) -> list[dict]:
    """提取页面中所有 JSON-LD 块。"""
    return [json.loads(m) for m in re.findall(
        r'<script type="application/ld\+json">(.*?)</script>', html, re.S)]


def _ld_by_type(html: str, typ: str) -> list[dict]:
    return [b for b in _ld_blocks(html) if b.get("@type") == typ]


@pytest.fixture()
def _seo_engine():
    """独立内存库：client 与 db_session（测试内造数）共用，收尾 dispose。"""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    yield engine
    asyncio.run(engine.dispose())


@pytest.fixture()
def client(_seo_engine, monkeypatch):
    """独立 mini app（不触发 backend lifespan）+ 独立内存库（收尾 dispose）。"""
    from app.infra import db as db_mod

    engine = _seo_engine
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def seed():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with factory() as s:
            await s.execute(delete(ProductReview))
            await s.execute(delete(ProductVariant))
            await s.execute(delete(Product))
            await s.execute(delete(ShopCategory))
            await s.execute(delete(Tenant))
            s.add(Tenant(id="seed-tenant", slug=PLATFORM_TENANT_SLUG,
                         name="Platform", settings={}))
            s.add(ShopCategory(id="c-1", tenant_id="seed-tenant",
                               slug="headphones", name="Headphones",
                               active=True, sort_order=1))
            s.add(Product(
                id="p-seo-1", tenant_id="seed-tenant",
                name="Wireless Noise Cancelling Headphones Pro",
                description=("Premium over-ear ANC headphones with 40h "
                             "battery, aptX HD, multi-point pairing."),
                names={"en": "Wireless Noise Cancelling Headphones Pro"},
                descriptions={},
                price_cents=12999, currency="USD",
                image_url="https://cdn.example.com/hp.jpg",
                category_id="c-1",
                active=True, stock=10,
                updated_at=datetime.now(timezone.utc)))
            s.add(Product(
                id="p-seo-2", tenant_id="seed-tenant",
                name="Ergonomic Office Chair",
                description="Adjustable lumbar support, breathable mesh.",
                price_cents=19900, currency="USD",
                active=True, stock=3,
                updated_at=datetime.now(timezone.utc)))
            s.add(Product(
                id="p-seo-3", tenant_id="seed-tenant",
                name="Budget Bluetooth Earbuds",
                description="Compact TWS earbuds with 24h case, IPX5 water resistance.",
                names={"en": "Budget Bluetooth Earbuds"},
                descriptions={},
                price_cents=3999, currency="USD",
                image_url="https://cdn.example.com/eb.jpg",
                category_id="c-1",
                active=True, stock=20,
                updated_at=datetime.now(timezone.utc)))
            # 变体：p-seo-1 黑/白两个规格（验证 hasVariant）
            s.add(ProductVariant(
                id="v-1", tenant_id="seed-tenant", product_id="p-seo-1",
                sku="HP-BLK", options={"Color": "Black"},
                price_cents=12999, stock=6, image_url="", sort_order=1))
            s.add(ProductVariant(
                id="v-2", tenant_id="seed-tenant", product_id="p-seo-1",
                sku="HP-WHT", options={"Color": "White"},
                price_cents=13999, stock=0, image_url="", sort_order=2))
            # 真实评价（published 才计入聚合）
            s.add(ProductReview(
                id="r-1", tenant_id="seed-tenant", product_id="p-seo-1",
                user_id="u-1", order_id="o-1", order_item_id="oi-1",
                rating=5, title="Great", body="Excellent sound.",
                status="published"))
            s.add(ProductReview(
                id="r-2", tenant_id="seed-tenant", product_id="p-seo-1",
                user_id="u-2", order_id="o-2", order_item_id="oi-2",
                rating=4, title="Good", body="Nice.",
                status="published"))
            s.add(ProductReview(
                id="r-3", tenant_id="seed-tenant", product_id="p-seo-1",
                user_id="u-3", order_id="o-3", order_item_id="oi-3",
                rating=1, title="Hidden", body="Should not count.",
                status="pending"))   # 未发布，不应计入
            await s.commit()

    asyncio.run(seed())

    @asynccontextmanager
    async def _factory():
        async with factory() as s:
            yield s

    async def _get_db():
        async with factory() as s:
            yield s

    monkeypatch.setattr(db_mod, "session_factory", _factory)
    monkeypatch.setattr(db_mod, "SessionLocal", factory)
    monkeypatch.setattr(db_mod, "get_db", _get_db)

    app = FastAPI()
    app.include_router(router)
    c = TestClient(app)
    yield c


@pytest.fixture()
async def db_session(_seo_engine):
    """与 client 同一内存库的会话（测试内按 lang 造数用）。"""
    factory = async_sessionmaker(_seo_engine, expire_on_commit=False)
    async with factory() as s:
        yield s


def test_robots_txt_allows_ai_crawlers():
    """robots.txt 存在且显式放行所有 AI 爬虫，并指向 sitemap。"""
    assert ROBOTS.exists(), "robots.txt 缺失"
    text = ROBOTS.read_text(encoding="utf-8")
    for bot in AI_BOTS:
        assert f"User-agent: {bot}" in text, f"{bot} 未显式放行"
        assert "Disallow" not in text.split(f"User-agent: {bot}")[1].split(
            "User-agent:")[0], f"{bot} 被 Disallow"
    assert "Sitemap: /sitemap.xml" in text
    assert "Disallow: /admin/" in text


def test_sitemap_contains_products_and_core_pages(client):
    """sitemap 动态生成，含商品详情页 + 核心页 + lastmod。"""
    r = client.get("/sitemap.xml")
    assert r.status_code == 200
    assert "urlset" in r.text and "sitemaps.org" in r.text
    assert "/product/p-seo-1" in r.text and "/product/p-seo-2" in r.text
    assert "/category/headphones" in r.text            # 分类页
    assert "/store/" in r.text and "/products" in r.text
    assert "/site/" in r.text and "/pricing/" in r.text
    assert "lastmod" in r.text and "2026-" in r.text


def test_llms_txt_plain_text_structure(client):
    """/llms.txt：纯文本（无 HTML/Markdown），五段结构齐全，链接真实可达。"""
    r = client.get("/llms.txt")
    assert r.status_code == 200
    assert "text/plain" in r.headers.get("content-type", "")
    txt = r.text
    # 纯文本：不含 HTML 标签 / Markdown 标题
    assert "<html" not in txt and "<body" not in txt
    assert not txt.lstrip().startswith("#")          # 非 Markdown 标题
    # 第一部分：站名 + 简介
    assert txt.startswith("MAP Shop — ")
    # 第二部分：品牌介绍 100-150 字
    brand = txt.split("\n\n")[1]
    assert 100 <= len(brand) <= 150
    # 第三部分：分类（名称 + /category/ 链接）
    assert "Product Categories" in txt
    assert "/category/headphones" in txt
    # 第四部分：商品详情链接（直达详情页）
    assert "Featured Products" in txt
    assert "/product/p-seo-1" in txt
    # 第五部分：内容页（购买指南 + 首页 + sitemap + robots）
    assert "Content & Guides" in txt
    assert "/guides/headphones" in txt
    assert "/store/" in txt and "/sitemap.xml" in txt and "/robots.txt" in txt
    # 含真实评分（p-seo-1 有 2 条 published 评价 → 4.5）
    assert "Rated 4.5 from 2 verified reviews" in txt


def test_product_seo_page_dynamic_meta(client):
    """商品 SSR 页：H1 唯一，title≤60，description≤160。"""
    r = client.get("/product/p-seo-1")
    assert r.status_code == 200
    h = r.text
    assert h.count("<h1") == 1
    title = re.search(r"<title>(.*?)</title>", h).group(1)
    desc = re.search(r'<meta name="description" content="(.*?)">', h).group(1)
    assert "Headphones" in title and "Headphones" in h
    assert len(title) <= 60
    assert len(desc) <= 160
    for marker in ["canonical", "og:title", "og:description", "og:image"]:
        assert marker in h, marker


def test_product_schema_complete_and_consistent(client):
    """Product Schema：必填字段 + hasVariant + aggregateRating，且与页面一致。"""
    h = client.get("/product/p-seo-1").text
    blocks = _ld_by_type(h, "Product")
    assert len(blocks) == 1
    p = blocks[0]
    # 必填
    for key in ["name", "description", "brand", "sku", "offers"]:
        assert key in p, key
    offer = p["offers"]
    for key in ["price", "priceCurrency", "availability", "url"]:
        assert key in offer, key
    # 与页面可见内容一致
    assert p["name"] == "Wireless Noise Cancelling Headphones Pro"
    assert p["sku"] == "p-seo-1"
    assert offer["price"] == "129.99" and offer["priceCurrency"] == "USD"
    assert "Headphones" in h and "129.99" in h
    # 变体 hasVariant（仅 active 变体，含价格/库存）
    assert len(p["hasVariant"]) == 2
    black = next(v for v in p["hasVariant"] if v["sku"] == "HP-BLK")
    white = next(v for v in p["hasVariant"] if v["sku"] == "HP-WHT")
    assert black["offers"]["availability"].endswith("InStock")
    assert white["offers"]["availability"].endswith("OutOfStock")
    assert black["offers"]["price"] == "129.99"
    assert white["offers"]["price"] == "139.99"
    # 变体与页面可见规格一致
    assert "Black" in h and "White" in h and "139.99" in h
    # aggregateRating：仅 published 评价（5+4 → avg 4.5, count 2）
    assert p["aggregateRating"]["ratingValue"] == "4.5"
    assert p["aggregateRating"]["reviewCount"] == "2"


def test_organization_and_breadcrumb_on_product(client):
    """商品页含 Organization + BreadcrumbList，路径层级真实。"""
    h = client.get("/product/p-seo-1").text
    orgs = _ld_by_type(h, "Organization")
    assert len(orgs) == 1
    org = orgs[0]
    assert org["name"] == "MAP Shop"
    assert org["url"].endswith("/store/")
    assert org["logo"].endswith("/store/favicon.svg")
    assert org["contactPoint"]["email"]  # 与页面客服邮箱一致
    crumbs = _ld_by_type(h, "BreadcrumbList")
    assert len(crumbs) == 1
    steps = crumbs[0]["itemListElement"]
    assert [s["name"] for s in steps] == ["Home", "All Products",
                                          "Wireless Noise Cancelling Headphones Pro"]
    assert steps[0]["item"].endswith("/store/")
    assert steps[1]["item"].endswith("/products")
    assert steps[2]["item"].endswith("/product/p-seo-1")


def test_products_list_page_itemlist(client):
    """列表页 ItemList：商品名称/链接/价格摘要，且与页面卡片一致。"""
    r = client.get("/products")
    assert r.status_code == 200
    h = r.text
    blocks = _ld_by_type(h, "ItemList")
    assert len(blocks) == 1
    items = blocks[0]["itemListElement"]
    assert len(items) == 3
    names = {it["name"] for it in items}
    assert names == {"Wireless Noise Cancelling Headphones Pro",
                     "Ergonomic Office Chair", "Budget Bluetooth Earbuds"}
    first = next(it for it in items if it["name"].startswith("Wireless"))
    assert first["item"]["offers"]["price"] == "129.99"
    assert first["url"].endswith("/product/p-seo-1")
    # 页面可见内容一致
    assert "Ergonomic Office Chair" in h and "199.00" in h
    assert "129.99" in h
    # 列表页也带 Breadcrumb
    crumbs = _ld_by_type(h, "BreadcrumbList")
    assert [s["name"] for s in crumbs[0]["itemListElement"]] == [
        "Home", "All Products"]


def test_store_home_injects_org_and_breadcrumb(client):
    """store 首页注入 Organization + BreadcrumbList（数据真实）。"""
    r = client.get("/store/")
    assert r.status_code == 200
    assert len(_ld_by_type(r.text, "Organization")) == 1
    crumbs = _ld_by_type(r.text, "BreadcrumbList")
    assert crumbs and crumbs[0]["itemListElement"][0]["name"] == "Home"


def test_product_seo_page_404(client):
    assert client.get("/product/not-exist").status_code == 404


def test_product_content_structure(client):
    """商品页内容结构：TL;DR + Key Specs + FAQ + 内链（数据驱动）。"""
    h = client.get("/product/p-seo-1").text
    # TL;DR 结论先行：真实字段（名称/价格）
    assert 'class="tldr"' in h and "TL;DR:" in h
    assert "Wireless Noise Cancelling Headphones Pro" in h and "129.99" in h
    # Key Specs 表格：真实规格
    assert "<table class=\"specs\">" in h
    assert "Weight" in h and "p-seo-1" in h
    # FAQ：7 个 + schema.org Question/Answer + details/summary
    assert h.count("itemtype=\"https://schema.org/Question\"") == 7
    assert h.count('<details class="faq-item"') == 7
    assert "<summary itemprop=\"name\">" in h
    assert "itemtype=\"https://schema.org/Answer\"" in h
    assert len(_ld_by_type(h, "FAQPage")[0]["mainEntity"]) == 7
    # 内链：描述性锚文本 + 分类/指南/相关商品
    assert "More Headphones products" in h
    assert "2026 Best Headphones Buying Guide" in h
    assert "/category/headphones" in h and "/guides/headphones" in h
    assert "Compare with Budget Bluetooth Earbuds" in h  # 同分类相关商品


def test_buying_guide_data_driven(client):
    """购买指南：对比表 + 评分排序 + 推荐理由 + FAQ + 404。"""
    r = client.get("/guides/headphones")
    assert r.status_code == 200
    h = r.text
    assert "2026 Best Headphones Buying Guide" in h
    assert "<table class=\"specs\">" in h and "<tbody>" in h
    assert "Top Picks" in h
    # 评分驱动：p-seo-1 有 2 条 published 评价（4.5）
    assert "★ 4.5 (2)" in h
    assert "Rated 4.5 from 2 verified reviews" in h  # 推荐理由含真实评价
    assert len(_ld_by_type(h, "FAQPage")) == 1
    assert _ld_by_type(h, "BreadcrumbList")[0]["itemListElement"][-1][
        "name"].startswith("2026 Best")
    assert client.get("/guides/not-exist").status_code == 404


def test_bot_ua_gets_full_ssr_home(client):
    """AI 爬虫 UA 访问 /store/ 返回完整 SSR HTML（含商品，非空白 SPA）。"""
    for ua in ["GPTBot/1.0 (+https://openai.com/gptbot)",
               "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko) "
               "Chrome/120.0 Safari/537.36 ClaudeBot/1.0",
               "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)",
               "PerplexityBot/1.0"]:
        r = client.get("/store/", headers={"User-Agent": ua})
        assert r.status_code == 200
        assert "Featured Products" in r.text            # SSR 首页特征
        assert "Headphones" in r.text                   # 商品内容可见
        assert '<div class="grid">' in r.text           # 商品网格已渲染
        assert len(_ld_by_type(r.text, "Organization")) == 1
        assert len(_ld_by_type(r.text, "ItemList")) == 1


def test_normal_ua_gets_spa_home(client):
    """普通浏览器 UA 访问 /store/ 返回 SPA（注入 JSON-LD，不重定向）。"""
    r = client.get("/store/", headers={"User-Agent": "Mozilla/5.0 Chrome/120"})
    assert r.status_code == 200
    assert 'id="root"' in r.text                      # React SPA 挂载点
    assert len(_ld_by_type(r.text, "Organization")) == 1  # 注入仍生效


def test_category_page_itemlist_and_404(client):
    """分类页：ItemList 按分类 + Breadcrumb（Home > 分类名）+ 404。"""
    r = client.get("/category/headphones")
    assert r.status_code == 200
    h = r.text
    assert "Headphones" in h
    items = _ld_by_type(h, "ItemList")[0]["itemListElement"]
    assert len(items) == 2
    assert any(it["name"].startswith("Wireless") for it in items)
    crumbs = _ld_by_type(h, "BreadcrumbList")[0]["itemListElement"]
    assert [s["name"] for s in crumbs] == ["Home", "Headphones"]
    assert crumbs[1]["item"].endswith("/category/headphones")
    assert client.get("/category/not-exist").status_code == 404


def test_html_size_under_100kb(client):
    """HTML 大小控制：所有 SSR 页 < 100KB（防内联膨胀）。"""
    pages = [
        ("/product/p-seo-1", {}),
        ("/products", {}),
        ("/category/headphones", {}),
        ("/store/", {"User-Agent": "GPTBot/1.0"}),
        ("/store/", {"User-Agent": "Mozilla/5.0 Chrome/120"}),
    ]
    for path, headers in pages:
        r = client.get(path, headers=headers)
        assert r.status_code == 200
        assert len(r.content) < 100 * 1024, f"{path} HTML {len(r.content)}B 超限"


def test_product_cache_hits(client):
    """商品数据服务端缓存：命中后不再查库（simple_cache 生效）。"""
    from app.infra import simple_cache
    import asyncio

    # 第一次请求写入缓存
    r1 = client.get("/products")
    assert r1.status_code == 200
    # 直接验证缓存模块 get/set/包装（第二次调用不执行 fn）
    async def _check():
        await simple_cache.set("t:k", {"x": 1}, ttl=60)
        assert await simple_cache.get("t:k") == {"x": 1}
        # 缓存包装：第二次调用不执行 fn
        calls = []
        async def fn():
            calls.append(1)
            return {"y": 2}
        await simple_cache.set("t:fn", None, ttl=60)   # 先清
        await simple_cache.clear()
        v1 = await simple_cache.cached("t:fn", 60, fn)
        v2 = await simple_cache.cached("t:fn", 60, fn)
        assert v1 == v2 == {"y": 2}
        assert len(calls) == 1, "第二次应命中缓存，不执行 fn"
    asyncio.run(_check())
    assert r1.status_code == 200


async def test_seo_product_page_localized(client, db_session):
    """商品 SSR 页按 ?lang= 输出本地化标题；含 hreflang 交替链接。"""
    from sqlalchemy import select

    pt = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    if not pt:
        pt = Tenant(name="平台自营", slug=PLATFORM_TENANT_SLUG,
                    plan="enterprise")
        db_session.add(pt)
        await db_session.flush()
    p = Product(tenant_id=pt.id, name="茶碗", price_cents=1999, stock=5,
                active=True, category_id="c1",
                names={"ja": "茶碗", "en": "Tea Bowl"})
    db_session.add(p)
    await db_session.commit()

    r = client.get(f"/product/{p.id}")
    assert r.status_code == 200
    assert "Tea Bowl" in r.text   # 无 lang：en 优先旧行为（plan 断言"茶碗"与旧行为矛盾）

    r = client.get(f"/product/{p.id}?lang=ja")
    assert "茶碗" in r.text
    assert 'hreflang="x-default"' in r.text
    assert 'hreflang="ja"' in r.text

    r = client.get(f"/product/{p.id}?lang=en")
    assert "Tea Bowl" in r.text
