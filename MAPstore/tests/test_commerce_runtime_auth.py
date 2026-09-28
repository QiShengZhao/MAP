"""Commerce service authentication must consult the Commerce identity owner."""
import importlib
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from starlette.requests import Request


COMMERCE_KEY = "commerce-runtime-auth-signing-key-32-bytes-min"


def _configure(monkeypatch):
    monkeypatch.setenv("COMMERCE_JWT_KEYS", json.dumps({"runtime": COMMERCE_KEY}))
    monkeypatch.setenv("COMMERCE_JWT_ACTIVE_KID", "runtime")
    monkeypatch.setenv("JWT_SECRET", "thor-runtime-key-32-bytes-that-is-different")


def _request_with_identity_transport(handler):
    app = FastAPI()
    app.state.commerce_identity_http_client = httpx.AsyncClient(
        base_url="http://commerce-identity.test",
        transport=httpx.MockTransport(handler),
    )
    return Request({
        "type": "http", "method": "GET", "scheme": "http",
        "path": "/v1/erp/dashboard", "raw_path": b"/v1/erp/dashboard",
        "query_string": b"", "headers": [],
        "server": ("service.test", 80), "client": ("127.0.0.1", 40000),
        "app": app,
    }), app


def _commerce_access_token():
    tokens = importlib.import_module("MAPstore.identity.tokens")
    return tokens.issue_access("user-1", "tenant-1", "owner")


async def test_service_auth_uses_live_commerce_identity_response(monkeypatch):
    _configure(monkeypatch)
    from MAPstore.core.config import settings
    monkeypatch.setattr(settings, "COMMERCE_AUTH_MODE", "commerce")
    monkeypatch.setattr(settings, "COMMERCE_IDENTITY_URL",
                        "http://commerce-identity.test")
    token = _commerce_access_token()
    called = []

    def handler(request):
        called.append(request)
        assert request.url.path == "/v1/auth/validate"
        assert request.headers["authorization"] == f"Bearer {token}"
        return httpx.Response(200, json={
            "user_id": "user-1", "tenant_id": "tenant-1", "role": "owner",
            "account_type": "merchant", "commerce_admin": False,
            "store_access": True, "actor_kind": "user",
        })

    request, app = _request_with_identity_transport(handler)
    auth_module = importlib.import_module("MAPstore.runtime.auth")
    context = await auth_module.get_auth(
        request, HTTPAuthorizationCredentials(scheme="Bearer", credentials=token))

    assert len(called) == 1
    assert (context.user_id, context.tenant_id, context.role) == (
        "user-1", "tenant-1", "owner")
    assert request.state.tenant_id == "tenant-1"
    await app.state.commerce_identity_http_client.aclose()


async def test_service_auth_fails_closed_when_identity_authority_is_unavailable(
        monkeypatch):
    _configure(monkeypatch)
    from MAPstore.core.config import settings
    monkeypatch.setattr(settings, "COMMERCE_AUTH_MODE", "commerce")
    monkeypatch.setattr(settings, "COMMERCE_IDENTITY_URL", "")
    token = _commerce_access_token()
    request, app = _request_with_identity_transport(
        lambda _request: httpx.Response(200, json={}))
    auth_module = importlib.import_module("MAPstore.runtime.auth")

    with pytest.raises(HTTPException) as error:
        await auth_module.get_auth(
            request, HTTPAuthorizationCredentials(scheme="Bearer", credentials=token))

    assert error.value.status_code == 503
    await app.state.commerce_identity_http_client.aclose()


async def test_service_auth_rejects_stale_or_malformed_identity_response(monkeypatch):
    _configure(monkeypatch)
    from MAPstore.core.config import settings
    monkeypatch.setattr(settings, "COMMERCE_AUTH_MODE", "commerce")
    monkeypatch.setattr(settings, "COMMERCE_IDENTITY_URL",
                        "http://commerce-identity.test")
    token = _commerce_access_token()
    request, app = _request_with_identity_transport(
        lambda _request: httpx.Response(200, json={
            "user_id": "user-1", "tenant_id": "another-tenant", "role": "owner",
            "account_type": "merchant", "commerce_admin": False,
            "store_access": True, "actor_kind": "user",
        }))
    auth_module = importlib.import_module("MAPstore.runtime.auth")

    with pytest.raises(HTTPException) as error:
        await auth_module.get_auth(
            request, HTTPAuthorizationCredentials(scheme="Bearer", credentials=token))

    assert error.value.status_code == 403
    await app.state.commerce_identity_http_client.aclose()


async def test_default_service_auth_rejects_thor_sessions(
        monkeypatch):
    _configure(monkeypatch)
    from MAPstore.core.config import settings
    assert settings.COMMERCE_AUTH_MODE == "commerce"
    auth_module = importlib.import_module("MAPstore.runtime.auth")
    request, _app = _request_with_identity_transport(
        lambda _request: (_ for _ in ()).throw(AssertionError(
            "Thor JWT must be rejected before live Commerce validation")))
    request.scope["path"] = "/v1/shop/cart"
    request.scope["raw_path"] = b"/v1/shop/cart"
    import jwt
    token = jwt.encode({"typ": "access", "sub": "legacy-user", "tid": "legacy-tenant",
                        "jti": "legacy-jti", "role": "owner", "padm": True},
                        "thor-runtime-key-32-bytes-that-is-different", algorithm="HS256")
    with pytest.raises(HTTPException) as error:
        await auth_module.get_auth(
            request, HTTPAuthorizationCredentials(scheme="Bearer", credentials=token))
    assert error.value.status_code == 401
