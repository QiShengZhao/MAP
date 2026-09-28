"""Catalog→ERP storefront DTO boundary tests owned by Commerce."""
import httpx
import pytest
from fastapi import HTTPException

from MAPstore.core.config import settings
from MAPstore.runtime import service_client
from MAPstore.runtime.erp_storefront_client import CommerceErpStorefrontClient
from MAPstore.services.shop_catalog.storefront import landing_page


pytestmark = pytest.mark.asyncio


async def test_storefront_client_reads_only_value_dtos(monkeypatch):
    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", "commerce-storefront-rpc-token")
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path,
                     request.headers.get("X-Internal-Token")))
        if request.url.path.endswith("/site"):
            return httpx.Response(200, json={"site": {
                "id": "site-1", "tenant_id": "tenant-1", "code": "main",
                "name": "Main", "theme": {"primary": "#000"}}})
        if request.url.path.endswith("/page"):
            return httpx.Response(200, json={"page": {
                "id": "page-1", "site_id": "site-1", "slug": "home",
                "title": "Home", "content": "legacy"}})
        return httpx.Response(200, json={"variants": [{
            "id": "variant-row", "variant_id": "a", "page_id": "page-1",
            "modules": [{"type": "hero", "title": "Sale"}],
            "traffic_pct": 100, "published": True}]})

    real = httpx.AsyncClient

    def factory(**kwargs):
        return real(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(service_client.httpx, "AsyncClient", factory)
    monkeypatch.setattr(settings, "COMMERCE_ERP_SERVICE_URL", "http://erp-svc")
    result = await landing_page(CommerceErpStorefrontClient(), tenant_id="tenant-1",
                                slug="home", session_id="s1")
    assert result["modules"] == [{"type": "hero", "title": "Sale"}]
    assert result["theme"]["primary"] == "#000"
    assert all(token == "commerce-storefront-rpc-token" for _, _, token in seen)


@pytest.mark.parametrize("operation", ["site", "page", "variants", "write"])
async def test_storefront_operations_fail_closed_without_erp_url(monkeypatch,
                                                                  operation):
    monkeypatch.setattr(settings, "COMMERCE_ERP_SERVICE_URL", "")
    client = CommerceErpStorefrontClient()
    with pytest.raises(HTTPException) as exc:
        if operation == "site":
            await client.resolve_site(tenant_id="tenant-1")
        elif operation == "page":
            await client.published_page(
                tenant_id="tenant-1", site_id="site-1", slug="home")
        elif operation == "variants":
            await client.published_variants(
                tenant_id="tenant-1", page_id="page-1")
        else:
            await client.upsert_page_variant(
                tenant_id="tenant-1", page_id="page-1", variant_id="a",
                modules=[], traffic_pct=100, published=True)
    assert exc.value.status_code == 503
