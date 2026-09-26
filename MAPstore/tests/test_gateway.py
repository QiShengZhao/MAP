"""Commerce's public gateway must not depend on Thor's process or code."""

from pathlib import Path

import httpx
import pytest
import yaml


@pytest.mark.asyncio
async def test_commerce_gateway_routes_and_preserves_http_contract(monkeypatch):
    from MAPstore.gateway.app import app

    for name in ("IDENTITY", "CATALOG", "ORDER", "SUPPORT", "ERP"):
        monkeypatch.setenv(f"COMMERCE_{name}_URL", f"http://{name.lower()}:8000")
    seen = []

    async def upstream(request):
        seen.append(request)
        return httpx.Response(
            201, content=b'{"ok":true}',
            headers=[("content-type", "application/json"),
                     ("set-cookie", "sid=a; HttpOnly"),
                     ("set-cookie", "csrf=b; SameSite=Lax")],
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as upstream_client:
        app.state.upstream_client = upstream_client
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                          base_url="http://gateway") as client:
                cases = [
                    ("GET", "/store/products?tag=a&tag=b", "catalog"),
                    ("GET", "/robots.txt", "catalog"),
                    ("GET", "/product/p1", "catalog"),
                    ("GET", "/v1/shop/products/p1", "catalog"),
                    ("POST", "/v1/shop/orders", "order"),
                    ("POST", "/v1/shop/contact", "support"),
                    ("GET", "/v1/support/tickets", "support"),
                    ("GET", "/v1/erp/catalog/model", "catalog"),
                    ("PATCH", "/v1/erp/orders/o1", "erp"),
                    ("GET", "/erp/orders", "erp"),
                    ("GET", "/v1/merchant/profile", "erp"),
                    ("GET", "/v1/platform/storefront", "catalog"),
                    ("POST", "/v1/auth/login", "identity"),
                ]
                for method, path, host in cases:
                    response = await client.request(
                        method, path, content=b"request-body" if method != "GET" else None,
                        headers={"authorization": "Bearer commerce", "x-request-id": "trace-1",
                                 "x-forwarded-for": "203.0.113.66",
                                 "x-forwarded-proto": "https",
                                 "x-real-ip": "203.0.113.66"},
                    )
                    assert response.status_code == 201, path
                    assert response.content == b'{"ok":true}'
                    assert len(response.headers.get_list("set-cookie")) == 2
                    sent = seen[-1]
                    assert sent.url.host == host, path
                    assert sent.url.raw_path.decode() == path, path
                    assert sent.headers["authorization"] == "Bearer commerce"
                    assert sent.headers["x-request-id"] == "trace-1"
                    assert "x-forwarded-for" not in sent.headers
                    assert "x-forwarded-proto" not in sent.headers
                    assert "x-real-ip" not in sent.headers
                    if method != "GET":
                        assert sent.content == b"request-body"
        finally:
            del app.state.upstream_client


@pytest.mark.asyncio
async def test_commerce_gateway_fails_closed_on_unconfigured_and_private_routes(monkeypatch):
    from MAPstore.gateway.app import app

    for name in ("IDENTITY", "CATALOG", "ORDER", "SUPPORT", "ERP"):
        monkeypatch.delenv(f"COMMERCE_{name}_URL", raising=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                  base_url="http://gateway") as client:
        assert (await client.get("/v1/auth/login")).status_code == 503
        assert (await client.get("/v1/shop/products")).status_code == 503
        assert (await client.get("/internal/secrets")).status_code == 404
        assert (await client.get("/v1/platform/users")).status_code == 404
        assert (await client.get("/v1/shopkeeper/private")).status_code == 404
        assert (await client.get("/docs")).status_code == 404
        assert (await client.get("/openapi.json")).status_code == 404
        assert (await client.get("/healthz")).status_code == 200
        assert (await client.get("/readyz")).status_code == 503
        monkeypatch.setenv("COMMERCE_IDENTITY_URL", "file:///etc/passwd")
        assert (await client.get("/v1/auth/login")).status_code == 503
        monkeypatch.setenv("COMMERCE_IDENTITY_URL", "http://identity:invalid")
        assert (await client.get("/v1/auth/login")).status_code == 503


@pytest.mark.asyncio
async def test_commerce_gateway_returns_503_when_upstream_is_down(monkeypatch):
    from MAPstore.gateway.app import app

    monkeypatch.setenv("COMMERCE_CATALOG_URL", "http://catalog:8000")

    async def unavailable(request):
        raise httpx.ConnectError("offline", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(unavailable)) as upstream:
        app.state.upstream_client = upstream
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                          base_url="http://gateway") as client:
                response = await client.get("/v1/shop/products")
                assert response.status_code == 503
                assert "catalog service unavailable" in response.text
        finally:
            del app.state.upstream_client


@pytest.mark.asyncio
async def test_commerce_gateway_readiness_checks_real_upstreams(monkeypatch):
    from MAPstore.gateway.app import app

    for name in ("IDENTITY", "CATALOG", "ORDER", "SUPPORT", "ERP"):
        monkeypatch.setenv(f"COMMERCE_{name}_URL", f"http://{name.lower()}:8000")
    seen = []
    identity_ready = False

    async def upstream(request):
        seen.append(request.url.host)
        return httpx.Response(503 if request.url.host == "identity" and not identity_ready else 200)

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as upstream_client:
        app.state.upstream_client = upstream_client
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                          base_url="http://gateway") as client:
                response = await client.get("/readyz")
                assert response.status_code == 503
                assert "identity" in seen
                identity_ready = True
                seen.clear()
                assert (await client.get("/readyz")).status_code == 200
                assert set(seen) == {"identity", "catalog", "order", "support", "erp"}
        finally:
            del app.state.upstream_client


def test_commerce_gateway_image_has_no_thor_source():
    dockerfile = Path(__file__).resolve().parents[1] / "gateway" / "Dockerfile"
    source = dockerfile.read_text()
    assert "COPY MAPstore/gateway /srv/MAPstore/gateway" in source
    assert "COPY thor" not in source
    assert "COPY ." not in source
    assert "thor.platform" not in source


def test_commerce_gateway_preview_is_opt_in_and_has_no_thor_identity_fallback():
    compose = Path(__file__).resolve().parents[2] / "docker-compose.shop.yml"
    service = yaml.safe_load(compose.read_text())["services"]["shop-gateway-preview"]
    assert service["profiles"] == ["separation-preview"]
    assert service["build"]["dockerfile"] == "MAPstore/gateway/Dockerfile"
    assert service["environment"]["COMMERCE_IDENTITY_URL"] == "${COMMERCE_IDENTITY_URL:-}"
    assert "thor.platform.main" not in str(service)
    assert "thor/Dockerfile" not in str(service)
