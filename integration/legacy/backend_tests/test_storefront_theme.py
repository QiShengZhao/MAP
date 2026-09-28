"""C5 storefront contract tests: Catalog consumes ERP DTOs, never ERP ORM."""
from dataclasses import dataclass, field

import pytest

from thor.domain.models import SellerShop
from MAPstore.services.shop_catalog.storefront import (
    landing_page, normalize_modules, select_variant, theme_tokens,
    upsert_page_variant,
)

pytestmark = pytest.mark.asyncio
TENANT = "tenant-c5"


@dataclass
class DtoErpStorefront:
    """In-process stand-in for the remote ERP storefront RPC service."""
    site: dict = field(default_factory=lambda: {
        "id": "site-c5", "tenant_id": TENANT, "code": "main", "name": "Main",
        "status": "published", "theme": {},
    })
    pages: dict = field(default_factory=lambda: {
        "home": {"id": "page-home", "site_id": "site-c5", "slug": "home",
                 "title": "Home", "content": "# Hello", "status": "published"},
    })
    variants: dict = field(default_factory=dict)

    async def resolve_site(self, *, tenant_id: str, site_code: str = ""):
        if tenant_id != self.site["tenant_id"]:
            return None
        return self.site if not site_code or site_code == self.site["code"] else None

    async def published_page(self, *, tenant_id: str, site_id: str, slug: str):
        page = self.pages.get(slug)
        if not page or tenant_id != self.site["tenant_id"] or page["site_id"] != site_id:
            return None
        return page if page.get("status") == "published" else None

    async def published_variants(self, *, tenant_id: str, page_id: str):
        if tenant_id != self.site["tenant_id"]:
            return []
        return [v for v in self.variants.get(page_id, {}).values() if v.get("published")]

    async def upsert_page_variant(self, *, tenant_id: str, page_id: str,
                                  variant_id: str, modules: list,
                                  traffic_pct: int, published: bool, **kwargs):
        if tenant_id != self.site["tenant_id"]:
            raise ValueError("unknown tenant")
        row = {"id": f"variant-{variant_id}", "page_id": page_id,
               "variant_id": variant_id, "modules": modules,
               "traffic_pct": traffic_pct, "published": published, **kwargs}
        self.variants.setdefault(page_id, {})[variant_id] = row
        return row


def test_normalize_legacy_content_to_html_module():
    assert normalize_modules("# Hello") == [{"type": "html", "html": "# Hello"}]


def test_theme_tokens_missing_theme_falls_back():
    site = {"tenant_id": TENANT, "code": "main", "name": "Main"}
    assert theme_tokens(site)["primary"] == "#2563eb"
    site["theme"] = {"primary": "#000"}
    assert theme_tokens(site)["primary"] == "#000"


def test_select_variant_is_stable_per_session():
    variants = [{"variant_id": "a", "traffic_pct": 50, "published": True},
                {"variant_id": "b", "traffic_pct": 50, "published": True}]
    first = select_variant(variants, session_id="s1", page_id="p1")
    assert select_variant(variants, session_id="s1", page_id="p1") is first


async def test_landing_page_renders_modules_and_theme():
    erp = DtoErpStorefront()
    await upsert_page_variant(erp, tenant_id=TENANT, page_id="page-home",
                              variant_id="b", modules=[{"type": "grid", "items": []}],
                              traffic_pct=100, published=True)
    result = await landing_page(erp, tenant_id=TENANT, slug="home", session_id="s1")
    assert result["variant_id"] == "b"
    assert result["modules"] == [{"type": "grid", "items": []}]
    assert result["theme"]["primary"] == "#2563eb"


async def test_unpublished_page_returns_none():
    erp = DtoErpStorefront()
    erp.pages["draft"] = {"id": "page-draft", "site_id": "site-c5", "slug": "draft",
                           "title": "Draft", "content": "x", "status": "draft"}
    assert await landing_page(erp, tenant_id=TENANT, slug="draft", session_id="s1") is None


async def test_variant_upsert_updates_remote_dto():
    erp = DtoErpStorefront()
    await upsert_page_variant(erp, tenant_id=TENANT, page_id="page-home", variant_id="hero",
                              modules=[{"type": "hero", "title": "Sale"}], traffic_pct=100,
                              published=True)
    await upsert_page_variant(erp, tenant_id=TENANT, page_id="page-home", variant_id="hero",
                              modules=[{"type": "hero", "title": "Updated"}], traffic_pct=50,
                              published=False)
    assert erp.variants["page-home"]["hero"]["modules"] == [{"type": "hero", "title": "Updated"}]
    assert await erp.published_variants(tenant_id=TENANT, page_id="page-home") == []


async def test_storefront_page_http_contract(client, db_session, monkeypatch):
    erp = DtoErpStorefront()
    await upsert_page_variant(erp, tenant_id=TENANT, page_id="page-home", variant_id="hero",
                              modules=[{"type": "hero", "title": "Sale"}], traffic_pct=100,
                              published=True)
    from MAPstore.services.shop_catalog import storefront_api
    from MAPstore.runtime.thor_platform_client import thor_platform_client
    monkeypatch.setattr(storefront_api, "erp_storefront_client", erp)

    class PlatformOwnerStub:
        async def seller_shop_by_slug(self, slug, db=None):
            assert slug == "c5-store"
            return {"exists": True, "tenant_id": TENANT,
                    "store_slug": slug, "status": "active"}

    monkeypatch.setattr(thor_platform_client, "seller_shop_by_slug",
                        PlatformOwnerStub().seller_shop_by_slug)
    response = await client.get("/v1/shop/storefront/pages/home",
                                params={"shop": "c5-store", "session_id": "s1"})
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["modules"] == [{"type": "hero", "title": "Sale"}]
    assert payload["variant_id"] == "hero"


@pytest.mark.parametrize("status,expected_slug", [("active", "preview-own"), ("pending", ""), (None, "")])
async def test_preview_shop_binding_uses_platform_tenant(client, db_session, monkeypatch,
                                                       status, expected_slug):
    from MAPstore.services.shop_catalog import storefront_api

    async def resolve_preview(_client, *, token):
        return {"tenant_id": TENANT, "page_id": "page-home", "modules": []}

    monkeypatch.setattr(storefront_api, "preview_page", resolve_preview)
    monkeypatch.setattr(storefront_api, "erp_storefront_client", DtoErpStorefront())

    class PlatformOwnerStub:
        async def seller_shop_by_tenant(self, tenant_id):
            if tenant_id == TENANT and status is not None:
                return {"exists": True, "tenant_id": TENANT,
                        "store_slug": "preview-own", "status": status}
            return {"exists": False, "tenant_id": tenant_id}

    monkeypatch.setattr(storefront_api, "thor_platform_client", PlatformOwnerStub())
    response = await client.get("/v1/shop/storefront/previews/binding-token")
    assert response.status_code == 200, response.text
    assert response.json()["tenant_id"] == TENANT
    assert response.json()["shop_slug"] == expected_slug


async def test_storefront_preview_frame_is_html_and_never_cacheable(client, monkeypatch, tmp_path):
    from MAPstore.core.config import settings
    from MAPstore.services.shop_catalog import seo, storefront_api

    shell = tmp_path / "index.html"
    shell.write_text("<html><head></head><body><div id='root'></div></body></html>",
                     encoding="utf-8")

    async def resolve_preview(_client, *, token):
        assert token == "preview-token-1234567890"
        return {"tenant_id": TENANT, "page_id": "page-home"}

    monkeypatch.setattr(storefront_api, "preview_page", resolve_preview)
    monkeypatch.setattr(seo, "_store_static_target", lambda _: shell)
    monkeypatch.setattr(settings, "COMMERCE_STOREFRONT_PREVIEW_FRAME_ANCESTORS",
                        ["'self'", "http://127.0.0.1:5175"])
    response = await client.get(
        "/v1/shop/storefront/previews/preview-token-1234567890/frame")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["cache-control"] == "no-store, private"
    assert response.headers["content-security-policy"].endswith(
        "frame-ancestors 'self' http://127.0.0.1:5175")
    assert "x-frame-options" not in response.headers
    assert "__MAP_STOREFRONT_PREVIEW__" in response.text
    assert "/v1/shop/storefront/previews/preview-token-1234567890" in response.text
