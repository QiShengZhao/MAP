"""Single-store SEO across the SPA shell and its public crawler routes."""

import json
import re
from unittest.mock import AsyncMock
from xml.etree import ElementTree

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from MAPstore.backend.domain.catalog_models import ProductVariant
from MAPstore.services.shop_catalog import seo

BASE = "https://store.example"


async def test_public_seo_binds_the_identity_store_before_reading_catalog(monkeypatch):
    db = AsyncMock()
    db.bind.dialect.name = "postgresql"
    monkeypatch.setattr(seo.platform_client, "platform_tenant_id", AsyncMock(return_value="platform-id"))
    assert await seo._platform_tenant_id(db) == "platform-id"
    db.execute.assert_awaited_once()
    sql, params = db.execute.await_args.args
    assert "app.tenant_id" in str(sql) and params == {"tid": "platform-id"}


@pytest.fixture
async def client(tmp_path, monkeypatch):
    shell = tmp_path / "store"
    shell.mkdir()
    (shell / "index.html").write_text("""<html lang="zh-CN"><head>
      <title>Old shop</title><link rel="canonical" href="https://elsewhere.example/">
      <meta property="og:image" content="/old.png"><meta name="twitter:title" content="Old shop">
      </head><body><div id="root"></div></body></html>""")
    monkeypatch.setattr(seo, "_MAPSTORE_STATIC", tmp_path)
    monkeypatch.setattr(seo.settings, "PUBLIC_BASE_URL", BASE + "/")

    async def platform(db):
        return "platform-id"

    async def uncached(key, ttl, load):
        return await load()

    monkeypatch.setattr(seo, "_platform_tenant_id", platform)
    monkeypatch.setattr(seo, "cached", uncached)
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        for model in (seo.Product, seo.ProductReview, ProductVariant, seo.ShopCategory):
            await connection.run_sync(model.__table__.create)
    async with async_sessionmaker(engine, expire_on_commit=False)() as db:
        db.add_all([
            seo.Product(id="lamp-id", slug="lamp", name="Desk lamp", tenant_id="platform-id",
                        names={"en": "Desk lamp", "de": "Schreibtischlampe"},
                        image_url="/media/lamp.jpg", price_cents=1299, currency="EUR", stock=0,
                        description="Lamp </script><b>text</b>", category_id="cat"),
            seo.Product(id="foreign", slug="lamp", name="Other seller", tenant_id="other"),
            seo.Product(id="hidden", slug="hidden", name="Hidden item", tenant_id="platform-id", active=False),
            ProductVariant(id="sku", sku="LAMP-BLUE", tenant_id="platform-id", product_id="lamp-id",
                           stock=1, price_cents=2499),
            ProductVariant(id="red", sku="LAMP-RED", tenant_id="platform-id", product_id="lamp-id",
                           stock=0, price_cents=1999, image_url="media/red.jpg"),
            ProductVariant(id="other-sku", sku="OTHER-SKU", tenant_id="other", product_id="lamp-id",
                           stock=1, price_cents=1),
            seo.ShopCategory(id="cat", tenant_id="platform-id", slug="lamps", name="Lighting"),
        ])
        await db.commit()
        app = FastAPI()
        app.include_router(seo.router)
        app.dependency_overrides[seo.get_db] = lambda: db
        async with AsyncClient(transport=ASGITransport(app=app), base_url=BASE) as http:
            yield http
    await engine.dispose()


def schemas(html, kind):
    blocks = re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)
    return [data for data in map(json.loads, blocks) if data["@type"] == kind]


@pytest.mark.parametrize("agent", ["Mozilla/5.0", "Twitterbot/1.0", "GPTBot/1.0"])
async def test_store_home_canonical_and_share_metadata(client, agent):
    response = await client.get("/store/?ref=track", headers={"user-agent": agent})
    assert response.status_code == 200
    assert "User-Agent" in response.headers.get("vary", "")
    html = response.text
    assert ("id=\"root\"" in html) == agent.startswith("Mozilla")
    assert "青花瓷" not in html and "US shipping" not in html and "Old shop" not in html
    assert "Other seller" not in html and "Hidden item" not in html
    assert html.count('rel="canonical"') == 1 and f'rel="canonical" href="{BASE}/store/"' in html
    title = re.search(r"<title>(.*?)</title>", html).group(1)
    for key, expected in [("og:url", BASE + "/store/"), ("og:title", title), ("twitter:title", title),
                          ("og:image", BASE + "/store/og-default.svg"), ("twitter:image", BASE + "/store/og-default.svg")]:
        assert html.count(f'"{key}"') == 1
        assert f'"{key}" content="{expected}"' in html
    assert len(schemas(html, "Organization")) == 1
    assert "ref=track" not in html
    if not agent.startswith("Mozilla"):
        assert len(schemas(html, "ItemList")[0]["itemListElement"]) == 1
        assert "24.99 EUR" in html


async def test_no_legacy_seller_pages_or_merchant_query_aliases(client):
    for url in ["/shop/other", "/product/lamp?shop=other", "/product/lamp?shop=other&shop=platform",
                "/product/lamp?shop=self&shop=other", "/product/foreign", "/product/hidden"]:
        assert (await client.get(url)).status_code == 404, url
    response = await client.get("/shop/platform")
    assert response.is_redirect and response.headers["location"] == "/store/"
    response = await client.get("/product/lamp-id?shop=self")
    assert response.is_redirect and "shop=" not in response.headers["location"]


async def test_product_uses_spa_canonical_and_catalog_variant_data(client):
    response = await client.get("/product/lamp?shop=self")
    assert response.status_code == 200
    html = response.text
    canonical = BASE + "/store/product/lamp"
    assert f'rel="canonical" href="{canonical}"' in html
    assert f'property="og:url" content="{canonical}"' in html
    assert f'property="og:image" content="{BASE}/media/lamp.jpg"' in html
    assert "OTHER-SKU" not in html and "?shop=" not in html and "US shipping" not in html
    assert "</script><b>" not in html
    product, = schemas(html, "Product")
    assert product["url"] == canonical and product["offers"]["price"] == "24.99"
    assert product["offers"]["availability"] == "https://schema.org/InStock"
    assert product["hasVariant"][0]["sku"] == "LAMP-BLUE"
    assert "brand" not in product and "sku" not in product
    assert "24.99 EUR" in html and "12.99 EUR" not in html


async def test_canonical_share_preserves_selected_sku_and_browser_shell(client):
    canonical = "/store/product/lamp"
    browser = await client.get(canonical)
    assert 'id="root"' in browser.text and "User-Agent" in browser.headers.get("vary", "")
    headers = {"user-agent": "Twitterbot/1.0"}
    german = await client.get(canonical + "?lang=de", headers=headers)
    assert 'hreflang="de"' in german.text and 'hreflang="ja"' not in german.text
    assert schemas(german.text, "Product")[0]["name"] == "Schreibtischlampe"
    bot = await client.get(canonical + "?variant=red&ref=private", headers=headers)
    assert "User-Agent" in bot.headers.get("vary", "")
    assert f'rel="canonical" href="{BASE}{canonical}"' in bot.text
    assert f'property="og:image" content="{BASE}/store/media/red.jpg"' in bot.text
    product, = schemas(bot.text, "Product")
    assert product["offers"]["url"] == BASE + canonical + "?variant=red"
    assert product["offers"]["price"] == "19.99"
    assert product["offers"]["availability"] == "https://schema.org/OutOfStock"
    assert product["hasVariant"][0]["offers"]["availability"] == "https://schema.org/InStock"
    for query in ["?variant=missing", "?variant=other-sku", "?shop=foreign&shop=self"]:
        assert (await client.get(canonical + query, headers=headers)).status_code == 404


async def test_sitemap_and_summary_use_the_public_single_store(client):
    urls = ElementTree.fromstring((await client.get("/sitemap.xml")).content)
    locations = [node.text for node in urls.findall(".//{*}loc")]
    assert BASE + "/store/product/lamp" in locations
    assert BASE + "/product/lamp" not in locations
    assert BASE + "/site/" in locations and BASE + "/pricing/" in locations
    for path in ["/llms.txt", "/products", "/category/lamps", "/guides/lamps"]:
        response = await client.get(path)
        assert response.status_code == 200
        assert "Other seller" not in response.text and "Hidden item" not in response.text
        assert "US storefront" not in response.text and "US shipping" not in response.text
        assert BASE + "/store/product/lamp" in response.text
        if path != "/llms.txt":
            assert "24.99 EUR" in response.text and "$12.99" not in response.text
    assert (await client.head("/store/")).content == b""
