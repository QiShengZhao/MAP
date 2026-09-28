import ast
from pathlib import Path

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from MAPstore.core.security import (
    BodySizeLimitMiddleware,
    SecurityHeadersMiddleware,
    rate_limit,
)


ROOT = Path(__file__).resolve().parents[2]


def test_security_headers_and_preview_frame_allowlist_are_commerce_owned(monkeypatch):
    import MAPstore.core.security as security

    monkeypatch.setattr(security.settings, "ENV", "production")
    monkeypatch.setattr(security.settings, "COMMERCE_GA_MEASUREMENT_ID", "G-test")
    monkeypatch.setattr(
        security.settings, "COMMERCE_NEWAPI_PUBLIC_URL",
        "https://newapi.shop.example/")
    monkeypatch.setattr(
        security.settings, "COMMERCE_STOREFRONT_PREVIEW_FRAME_ANCESTORS",
        ["'self'", "https://editor.shop.example"])
    app = FastAPI()
    app.add_middleware(SecurityHeadersMiddleware)

    @app.get("/ordinary")
    async def ordinary():
        return {"ok": True}

    @app.get("/v1/shop/storefront/previews/token/frame")
    async def preview():
        from fastapi.responses import HTMLResponse
        return HTMLResponse("<html>preview</html>")

    client = TestClient(app)
    ordinary = client.get("/ordinary")
    preview = client.get("/v1/shop/storefront/previews/token/frame")

    assert ordinary.headers["x-frame-options"] == "DENY"
    assert ordinary.headers["strict-transport-security"].startswith("max-age=")
    assert "frame-ancestors 'none'" in ordinary.headers["content-security-policy"]
    assert "x-frame-options" not in preview.headers
    assert "frame-ancestors 'self' https://editor.shop.example" in preview.headers[
        "content-security-policy"]
    csp = security._csp()
    assert "frame-src 'self' https://newapi.shop.example" in csp
    assert "https://www.googletagmanager.com" in csp


def test_body_limit_returns_413_before_route_execution(monkeypatch):
    import MAPstore.core.security as security

    monkeypatch.setattr(security.settings, "MAX_BODY_BYTES", 4)
    app = FastAPI()
    app.add_middleware(BodySizeLimitMiddleware)
    app.add_middleware(security.SecurityHeadersMiddleware)
    visited = []

    @app.post("/upload")
    async def upload():
        visited.append(True)
        return {"ok": True}

    response = TestClient(app).post("/upload", content=b"12345")
    assert response.status_code == 413
    assert response.json() == {"detail": "payload too large"}
    assert not visited


@pytest.mark.asyncio
async def test_rate_limit_uses_commerce_redis_namespace_and_fails_closed(monkeypatch):
    import MAPstore.core.security as security

    calls = []

    class Redis:
        async def eval(self, script, numkeys, key, now, window, limit):
            calls.append((key, window, limit))
            return 0

    async def redis():
        return Redis()

    monkeypatch.setattr(security, "get_redis", redis)
    request = Request({
        "type": "http", "method": "GET", "path": "/limited",
        "raw_path": b"/limited", "query_string": b"",
        "headers": [], "client": ("192.0.2.3", 1234),
        "server": ("test", 80), "scheme": "http",
    })
    request.state.tenant_id = "tenant-1"
    with pytest.raises(security.HTTPException) as exc:
        await rate_limit(request, "5/minute", "test")
    assert exc.value.status_code == 429
    assert calls[0][0].startswith("commerce:rl:")
    assert calls[0][1:] == (60_000, 5)

    async def unavailable():
        raise RuntimeError("private redis endpoint")

    monkeypatch.setattr(security, "get_redis", unavailable)
    with pytest.raises(security.HTTPException) as exc:
        await rate_limit(request, "5/minute", "test")
    assert exc.value.status_code == 503
    assert "private redis endpoint" not in str(exc.value.detail)


def test_commerce_services_and_image_do_not_use_thor_hardening():
    for service in ("shop_catalog", "shop_order", "shop_support", "shop_erp"):
        path = ROOT / "MAPstore/services" / service / "main.py"
        tree = ast.parse(path.read_text())
        imports = [node.module for node in ast.walk(tree)
                   if isinstance(node, ast.ImportFrom)]
        assert "thor.security.hardening" not in imports
        assert "MAPstore.core.security" in imports

    order_api = (ROOT / "MAPstore/services/shop_order/api.py").read_text()
    assert "from MAPstore.core.security import rate_limit" in order_api
    assert "from thor.security.hardening import rate_limit" not in order_api
    dockerfile = (ROOT / "MAPstore/services/Dockerfile.microservice").read_text()
    assert "MAPstore/core/security.py" in dockerfile
    assert "thor/security/hardening.py" not in dockerfile
    for relative in ("docker-compose.yml", "docker-compose.shop.yml",
                     "MAPstore/deploy/k8s-shop.yaml"):
        config = (ROOT / relative).read_text()
        assert "COMMERCE_MAX_BODY_BYTES" in config
        assert "COMMERCE_RATE_LIMIT_DEFAULT" in config
        assert "COMMERCE_STOREFRONT_PREVIEW_FRAME_ANCESTORS" in config
