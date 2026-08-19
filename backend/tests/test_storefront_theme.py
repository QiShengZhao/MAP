"""C5 店铺装修：旧页模块归一、主题缺省、A/B 同 session 稳定。"""
import pytest

from MAPstore.backend.domain.c5_storefront_models import ErpWebsitePageVariant
from MAPstore.backend.domain.erp_models import ErpWebsitePage, ErpWebsiteSite
from app.domain.models import SellerShop
from MAPstore.services.shop_catalog.storefront import (
    landing_page, normalize_modules, select_variant, theme_tokens,
    upsert_page_variant)

pytestmark = pytest.mark.asyncio

TENANT = "tenant-c5"


async def _site(db):
    site = ErpWebsiteSite(
        tenant_id=TENANT, code="main", name="Main", status="published",
        is_default=True)
    db.add(site)
    await db.flush()
    return site


async def _page(db, site, slug="home", content="# Hello"):
    page = ErpWebsitePage(
        tenant_id=TENANT, site_id=site.id, slug=slug, title="Home",
        content=content, status="published", page_type="custom")
    db.add(page)
    await db.flush()
    return page


def test_normalize_legacy_content_to_html_module():
    assert normalize_modules("# Hello") == [
        {"type": "html", "html": "# Hello"}]


def test_theme_tokens_missing_theme_falls_back():
    site = ErpWebsiteSite(tenant_id=TENANT, code="main", name="Main")
    assert theme_tokens(site)["primary"] == "#2563eb"
    site.theme = {"primary": "#000"}
    assert theme_tokens(site)["primary"] == "#000"


def test_select_variant_is_stable_per_session():
    variants = [
        ErpWebsitePageVariant(variant_id="a", traffic_pct=50, published=True),
        ErpWebsitePageVariant(variant_id="b", traffic_pct=50, published=True),
    ]
    first = select_variant(variants, session_id="s1", page_id="p1")
    second = select_variant(variants, session_id="s1", page_id="p1")
    assert first is second


async def test_landing_page_renders_modules_and_theme(db_session):
    site = await _site(db_session)
    page = await _page(db_session, site, content="# Legacy hero")
    await upsert_page_variant(
        db_session, tenant_id=TENANT, page_id=page.id, variant_id="b",
        modules=[{"type": "grid", "items": []}], traffic_pct=100,
        published=True)
    result = await landing_page(db_session, tenant_id=TENANT, slug="home",
                                session_id="s1")
    assert result is not None
    assert result["variant_id"] == "b"
    assert result["modules"][0]["type"] == "grid"
    assert result["theme"]["primary"] == "#2563eb"


async def test_unpublished_page_returns_none(db_session):
    site = await _site(db_session)
    await _page(db_session, site, slug="draft", content="x")
    # 未发布页面没有 status=published，实际创建时 status 已经是 published；
    # 这里把 status 改回 draft 验证 landing_page 过滤
    from sqlalchemy import update
    await db_session.execute(update(ErpWebsitePage).where(
        ErpWebsitePage.tenant_id == TENANT,
        ErpWebsitePage.slug == "draft").values(status="draft"))
    result = await landing_page(db_session, tenant_id=TENANT, slug="draft",
                                session_id="s1")
    assert result is None


async def test_storefront_page_http_contract(client, db_session):
    site = await _site(db_session)
    page = await _page(db_session, site, content="legacy")
    await upsert_page_variant(
        db_session, tenant_id=TENANT, page_id=page.id, variant_id="hero",
        modules=[{"type": "hero", "title": "Sale"}], traffic_pct=100,
        published=True)
    db_session.add(SellerShop(
        tenant_id=TENANT, store_name="C5 Store", store_slug="c5-store",
        status="active"))
    await db_session.commit()

    response = await client.get("/v1/shop/storefront/pages/home", params={
        "shop": "c5-store", "session_id": "s1"})

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["modules"] == [{"type": "hero", "title": "Sale"}]
    assert payload["variant_id"] == "hero"
