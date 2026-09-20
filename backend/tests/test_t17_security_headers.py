import httpx
import pytest
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from fastapi.responses import HTMLResponse
from starlette.requests import Request

from thor_platform.config import settings
from thor_platform.observability.http_contract import install_http_contract
from thor_platform.observability.http_contract import structured_error
from thor.security.hardening import SecurityHeadersMiddleware


@pytest.mark.asyncio
async def test_local_errors_are_safe_and_hsts_is_production_only(monkeypatch):
    app = FastAPI()
    app.add_middleware(SecurityHeadersMiddleware)
    install_http_contract(app)

    @app.get("/boom")
    async def boom():
        raise HTTPException(
            500,
            'Traceback (most recent call last): postgres://u:p@db/app '
            'jwt=eyJhbGciOiJIUzI1NiJ9.x.y File "/Users/secret/app.py"',
        )

    monkeypatch.setattr(settings, "ENV", "test")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as client:
        response = await client.get("/boom", headers={"X-Request-Id": "t17-safe-1"})
    body = response.json()
    assert response.status_code == 500
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert "Strict-Transport-Security" not in response.headers
    assert "Traceback" not in response.text
    assert "postgres://" not in response.text
    assert "jwt=" not in response.text
    assert "/Users/secret" not in response.text
    assert body["request_id"] == "t17-safe-1"


@pytest.mark.asyncio
async def test_preview_frame_keeps_explicit_same_origin_embedding_contract():
    app = FastAPI()
    app.add_middleware(SecurityHeadersMiddleware)

    @app.get("/v1/shop/storefront/previews/t17/frame")
    async def preview():
        return HTMLResponse("<html><body>preview</body></html>")

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as client:
        response = await client.get("/v1/shop/storefront/previews/t17/frame")
    assert response.status_code == 200
    assert "X-Frame-Options" not in response.headers
    assert "frame-ancestors" in response.headers["Content-Security-Policy"]
    assert "'none'" not in response.headers["Content-Security-Policy"]


def test_structured_business_reason_and_path_survive_without_copying_secrets():
    safe = structured_error(
        422,
        {"message": "商品不可售", "reason": "out_of_stock",
         "path": "items[0].variant_id", "secret": "jwt=eyJsecret.value.sig"},
        "t17-details-1",
    )
    assert safe["error"]["message"] == "商品不可售"
    assert safe["error"]["details"] == {
        "reason": "out_of_stock", "path": "items[0].variant_id"
    }
    assert "secret" not in safe["error"]["details"]


@pytest.mark.asyncio
async def test_rate_limit_dependency_failure_is_secret_safe_and_fail_closed(monkeypatch):
    from app.security import hardening

    async def unavailable():
        raise ConnectionError("redis://user:password@cache.internal/0")

    monkeypatch.setattr(hardening, "get_redis", unavailable)
    request = Request({
        "type": "http", "method": "POST", "path": "/v1/auth/register",
        "headers": [], "query_string": b"",
        "client": ("127.0.0.1", 1), "scheme": "http",
    })
    with pytest.raises(HTTPException) as exc:
        await hardening.rate_limit(request, rule="5/minute", key_suffix="t17")
    assert exc.value.status_code == 503
    assert exc.value.detail == "rate limiting unavailable"


@pytest.mark.asyncio
async def test_validation_contract_does_not_echo_sensitive_input():
    class Payload(BaseModel):
        quantity: int

    app = FastAPI()
    install_http_contract(app)

    @app.post("/write")
    async def write(payload: Payload):
        return payload

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as client:
        response = await client.post(
            "/write",
            headers={"X-Request-Id": "t17-validation-1"},
            json={"quantity": "postgres://user:password@db/shop"},
        )
    assert response.status_code == 422
    assert "postgres://" not in response.text
    assert "password@db" not in response.text
    assert "input" not in response.json()["error"]["issues"][0]
    assert "ctx" not in response.json()["error"]["issues"][0]
