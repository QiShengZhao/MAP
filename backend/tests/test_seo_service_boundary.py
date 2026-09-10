"""Static ownership checks for Catalog-owned SEO/SSR routes."""
from __future__ import annotations

import ast
import json
from pathlib import Path

import httpx
import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import routes_store_gateway
from app.config import settings


ROOT = Path(__file__).resolve().parents[2]
SEO = ROOT / "MAPstore" / "services" / "shop_catalog" / "seo.py"
PLATFORM_MAIN = ROOT / "backend" / "app" / "main.py"
LEGACY = ROOT / "backend" / "app" / "api" / "routes_seo.py"


def _imports(path: Path) -> set[tuple[str, str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: set[tuple[str, str]] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            found.update((node.module or "", alias.name) for alias in node.names)
        elif isinstance(node, ast.Import):
            found.update((alias.name, "") for alias in node.names)
    return found


def test_seo_has_one_catalog_canonical_implementation() -> None:
    assert SEO.is_file()
    assert not LEGACY.exists(), "backend SEO compatibility implementation is forbidden"
    imports = _imports(SEO)
    assert ("app.infra.db", "get_db_for") in imports
    assert ("app.infra.db_bindings", "CATALOG") in imports
    assert ("app.infra.db", "get_db") not in imports
    assert ("app.domain.models", "SellerShop") not in imports


def test_platform_is_only_a_gateway_mount_for_catalog_seo() -> None:
    source = PLATFORM_MAIN.read_text(encoding="utf-8")
    assert "routes_seo" not in source
    assert "micro_catalog_seo" not in source
    assert "routes_store_gateway" in source
    gateway = ROOT / "backend" / "app" / "api" / "routes_store_gateway.py"
    assert not any(module.startswith("MAPstore.services")
                   for module, _ in _imports(gateway))
    assert not any(module.startswith("MAPstore.services")
                   for module, _ in _imports(PLATFORM_MAIN))
    assert '@router.api_route("/internal/' not in gateway.read_text(encoding="utf-8")


def test_catalog_process_exposes_public_seo_router() -> None:
    source = (ROOT / "MAPstore" / "services" / "shop_catalog" / "main.py").read_text(
        encoding="utf-8")
    assert "from MAPstore.services.shop_catalog import seo as catalog_seo" in source
    assert "app.include_router(catalog_seo.router)" in source


@pytest.mark.parametrize(("setting_name", "path"), [
    ("CATALOG_SERVICE_URL", "/sitemap.xml"),
    ("CATALOG_SERVICE_URL", "/v1/shop/marketplace/products"),
    ("CATALOG_SERVICE_URL", "/v1/platform/storefront/pages"),
    ("ORDER_SERVICE_URL", "/v1/shop/orders"),
    ("SUPPORT_SERVICE_URL", "/v1/support/tickets"),
    ("ERP_SERVICE_URL", "/v1/erp/inventory"),
])
def test_gateway_fails_closed_without_service_url(
        monkeypatch, setting_name: str, path: str) -> None:
    monkeypatch.setattr(settings, setting_name, "")
    app = FastAPI()
    app.include_router(routes_store_gateway.router)
    response = TestClient(app).get(path)
    assert response.status_code == 503


def test_gateway_preserves_catalog_response(monkeypatch) -> None:
    async def fake_request(request, setting_name, service_name):
        assert setting_name == "CATALOG_SERVICE_URL"
        assert service_name == "catalog"
        assert request.url.path == "/product/blue-vase"
        assert request.query_params["lang"] == "zh-CN"
        return httpx.Response(
            301, content=b"moved",
            headers={"content-type": "text/plain", "location": "/product/vase"})

    monkeypatch.setattr(routes_store_gateway, "_service_request", fake_request)
    app = FastAPI()
    app.include_router(routes_store_gateway.router)
    response = TestClient(app).get(
        "/product/blue-vase?lang=zh-CN", follow_redirects=False)
    assert response.status_code == 301
    assert response.content == b"moved"
    assert response.headers["location"] == "/product/vase"


@pytest.mark.parametrize("path", ["/v1/shop/marketplace/products", "/store", "/store/", "/store/assets/app.js",
                                  "/store/product/blue-vase"])
def test_storefront_html_assets_and_deep_links_stay_catalog_owned(
        monkeypatch, path: str) -> None:
    """Platform must not bypass Catalog's redirect and SEO injection."""
    calls = []

    async def fake_request(request, setting_name, service_name):
        calls.append((request.url.path, setting_name, service_name))
        return httpx.Response(200, content=b"catalog-owned")

    monkeypatch.setattr(routes_store_gateway, "_service_request", fake_request)
    app = FastAPI()
    app.include_router(routes_store_gateway.router)
    response = TestClient(app).get(path)
    assert response.status_code == 200
    assert response.content == b"catalog-owned"
    assert calls == [(path, "CATALOG_SERVICE_URL", "catalog")]


def test_gateway_forwards_method_body_auth_and_response_headers(monkeypatch) -> None:
    seen = {}

    async def fake_request(request, setting_name, service_name):
        seen.update(method=request.method, body=await request.body(),
                    auth=request.headers.get("authorization"),
                    query=list(request.query_params.multi_items()),
                    setting=setting_name, service=service_name)
        return httpx.Response(
            201, content=b'{"ok":true}',
            headers=[("content-type", "application/json"),
                     ("location", "/v1/shop/orders/o-1"),
                     ("set-cookie", "a=1; Path=/"),
                     ("set-cookie", "b=2; Path=/")])

    monkeypatch.setattr(routes_store_gateway, "_service_request", fake_request)
    app = FastAPI()
    app.include_router(routes_store_gateway.router)
    response = TestClient(app).post(
        "/v1/shop/orders?expand=items&expand=payments",
        headers={"Authorization": "Bearer token"}, json={"sku": "x"})
    assert response.status_code == 201
    assert response.json() == {"ok": True}
    assert response.headers["location"] == "/v1/shop/orders/o-1"
    assert response.headers.get_list("set-cookie") == ["a=1; Path=/", "b=2; Path=/"]
    assert seen["method"] == "POST"
    assert json.loads(seen["body"]) == {"sku": "x"}
    assert seen["auth"] == "Bearer token"
    assert seen["query"] == [("expand", "items"), ("expand", "payments")]
    assert (seen["setting"], seen["service"]) == (
        "ORDER_SERVICE_URL", "order")


def test_gateway_http_transport_preserves_request_contract(monkeypatch) -> None:
    seen = {}

    class FakeAsyncClient:
        def __init__(self, **kwargs):
            seen["client_kwargs"] = kwargs

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def request(self, method, url, **kwargs):
            seen.update(method=method, url=url, **kwargs)
            return httpx.Response(
                202, content=b"accepted",
                headers={"content-type": "text/plain", "x-upstream": "order"})

    monkeypatch.setattr(settings, "ORDER_SERVICE_URL", "http://shop-order:8000/")
    monkeypatch.setattr(routes_store_gateway.httpx, "AsyncClient", FakeAsyncClient)
    app = FastAPI()
    app.include_router(routes_store_gateway.router)
    response = TestClient(app).patch(
        "/v1/shop/orders/o-1?expand=items&expand=payment",
        headers={"Authorization": "Bearer token", "X-Tenant-Id": "tenant-1"},
        content=b'{"note":"ship"}')

    assert response.status_code == 202
    assert response.content == b"accepted"
    assert response.headers["x-upstream"] == "order"
    assert seen["method"] == "PATCH"
    assert seen["url"] == "http://shop-order:8000/v1/shop/orders/o-1"
    assert seen["params"] == [("expand", "items"), ("expand", "payment")]
    assert seen["headers"]["authorization"] == "Bearer token"
    assert seen["headers"]["x-tenant-id"] == "tenant-1"
    assert "host" not in seen["headers"]
    assert "content-length" not in seen["headers"]
    assert seen["content"] == b'{"note":"ship"}'
    assert seen["follow_redirects"] is False


def test_gateway_uses_longest_domain_ownership_and_hides_internal(monkeypatch) -> None:
    calls = []

    async def fake_request(request, setting_name, service_name):
        calls.append((request.url.path, setting_name, service_name))
        return httpx.Response(204)

    monkeypatch.setattr(routes_store_gateway, "_service_request", fake_request)
    app = FastAPI()
    app.include_router(routes_store_gateway.router)
    client = TestClient(app)
    expected = [
        ("/v1/shop/products/p-1", "CATALOG_SERVICE_URL", "catalog"),
        ("/v1/shop/contact", "SUPPORT_SERVICE_URL", "support"),
        ("/v1/support/tickets", "SUPPORT_SERVICE_URL", "support"),
        ("/v1/erp/catalog/model/products/p-1", "CATALOG_SERVICE_URL", "catalog"),
        ("/v1/platform/storefront/pages", "CATALOG_SERVICE_URL", "catalog"),
        ("/v1/erp/inventory", "ERP_SERVICE_URL", "erp"),
        ("/v1/merchant/products", "ERP_SERVICE_URL", "erp"),
    ]
    for path, _setting, _service in expected:
        assert client.get(path).status_code == 204
    assert calls == expected
    assert client.get("/internal/catalog/products").status_code == 404


def test_ingress_routes_public_storefront_to_catalog() -> None:
    required = {"/sitemap.xml", "/llms.txt", "/products", "/product/",
                "/shop/", "/category/", "/guides/", "/store"}
    for relative in ("backend/deploy/k8s-shop.yaml",
                     "backend/deploy/k8s-local.yaml"):
        docs = yaml.safe_load_all((ROOT / relative).read_text(encoding="utf-8"))
        ingress = next(doc for doc in docs if doc and doc.get("kind") == "Ingress")
        routes = {item["path"]: item["backend"]["service"]["name"]
                  for item in ingress["spec"]["rules"][0]["http"]["paths"]}
        assert required <= routes.keys()
        assert all(routes[path] == "shop-catalog" for path in required)
        assert routes["/v1/shop/contact"] == "shop-support"
        assert routes["/v1/shop"] == "shop-order"
        assert routes["/v1/support"] == "shop-support"
        assert routes["/v1/erp"] == "shop-erp"
        assert routes["/v1/merchant"] == "shop-erp"
        for prefix in ("/v1/erp/catalog/model", "/v1/erp/storefront",
                       "/v1/platform/storefront",
                       "/v1/erp/ugc", "/v1/shop/catalog/model",
                       "/v1/shop/storefront", "/v1/shop/ugc"):
            assert routes[prefix] == "shop-catalog"


def test_ingress_never_publishes_platform_internal_endpoints() -> None:
    """The ``/`` fallback must not turn ``/internal/*`` into public API."""
    for relative in ("backend/deploy/k8s-shop.yaml",
                     "backend/deploy/k8s-local.yaml"):
        docs = yaml.safe_load_all((ROOT / relative).read_text(encoding="utf-8"))
        ingress = next(doc for doc in docs
                       if doc and doc.get("kind") == "Ingress")
        annotations = ingress["metadata"].get("annotations", {})
        snippet = annotations.get("nginx.ingress.kubernetes.io/server-snippet", "")
        assert "location ~ ^/internal(?:/|$)" in snippet
        paths = ingress["spec"]["rules"][0]["http"]["paths"]
        assert not any(item["path"].startswith("/internal") for item in paths)
