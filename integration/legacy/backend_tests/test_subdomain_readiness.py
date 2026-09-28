"""Readiness must not be redirected into the SPA by host routing."""
import pytest
from fastapi import Request
from fastapi.responses import JSONResponse
from thor.platform.main import _admin_host_rewrite

@pytest.mark.parametrize("host", ["erp.metaflowing.com", "admin.metaflowing.com"])
async def test_readiness_reaches_backend_on_product_subdomains(host):
    reached = []
    async def backend(request):
        reached.append(request.url.path)
        return JSONResponse({"ok": True})
    request = Request({"type": "http", "method": "GET", "path": "/readyz", "headers": [(b"host", host.encode())], "query_string": b"", "scheme": "https"})
    response = await _admin_host_rewrite(request, backend)
    assert response.status_code == 200
    assert "location" not in response.headers
    assert response.media_type == "application/json"
    assert reached == ["/readyz"]

@pytest.mark.parametrize("host,prefix", [("erp.metaflowing.com", "/erp/"), ("admin.metaflowing.com", "/admin/")])
async def test_page_basename_redirect_is_retained(host, prefix):
    async def backend(request):
        raise AssertionError("page redirect should be handled by host routing")
    request = Request({"type": "http", "method": "GET", "path": "/orders", "headers": [(b"host", host.encode())], "query_string": b"", "scheme": "https"})
    response = await _admin_host_rewrite(request, backend)
    assert response.status_code == 307
    assert response.headers["location"] == prefix + "orders"
