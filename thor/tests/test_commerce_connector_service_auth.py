"""Commerce connector credentials grant only agent verification/usage ingress."""
import importlib
import importlib.util
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient


INTERNAL = "thor-internal-credential-0000000000000001"
CONNECTOR = "commerce-agent-connector-00000000000001"
PATHS = ("/internal/agent/assertions/verify", "/internal/agent/resolve", "/internal/platform/usage-records")


@pytest.fixture(autouse=True)
def credentials_environment(monkeypatch):
    monkeypatch.setenv("ENV", "test")
    monkeypatch.setenv("INTERNAL_TOKEN", INTERNAL)
    monkeypatch.setenv("COMMERCE_THOR_CONNECTOR_TOKEN", CONNECTOR)


def credentials():
    name = "thor.core.service_credentials"
    assert importlib.util.find_spec(name) is not None, "Thor must own narrow ingress verification"
    return importlib.import_module(name)


def request(path, *, identity="commerce-agent-connector", token=CONNECTOR, method="POST", extra=()):
    headers = [(b"x-internal-token", token.encode())]
    if identity is not None:
        headers.append((b"x-service-identity", identity.encode()))
    return Request({"type": "http", "method": method, "path": path,
                    "headers": headers + list(extra), "query_string": b""})


def denied(status, fn, *args):
    with pytest.raises(HTTPException) as error:
        fn(*args)
    assert error.value.status_code == status


@pytest.mark.parametrize("path", PATHS)
def test_connector_token_is_identity_bound_and_limited_to_three_posts(path):
    credentials().require_commerce_thor_connector(request(path), CONNECTOR)
    denied(403, credentials().require_commerce_thor_connector,
           request(path, identity="commerce-admin"), CONNECTOR)
    denied(403, credentials().require_commerce_thor_connector,
           request(path, identity=None), CONNECTOR)
    denied(403, credentials().require_commerce_thor_connector,
           request(path, method="GET"), CONNECTOR)
    denied(403, credentials().require_commerce_thor_connector,
           request(path, token=INTERNAL), INTERNAL)


@pytest.mark.parametrize("path", ["/internal/platform/model/chat", "/internal/platform/analytics/query", "/internal/artifacts", "/internal/platform/tenant", "/internal/agent/resolve/"])
def test_connector_has_no_general_thor_authority(path):
    denied(403, credentials().require_commerce_thor_connector, request(path), CONNECTOR)
    denied(403, credentials().require_thor_internal_request, request(path), CONNECTOR)


def test_missing_revoked_and_duplicate_connector_credentials_fail_closed(monkeypatch):
    module = credentials()
    denied(403, module.require_commerce_thor_connector, request(PATHS[0], token="old-token"), "old-token")
    denied(403, module.require_commerce_thor_connector,
           request(PATHS[0], extra=[(b"x-service-identity", b"commerce-admin")]), CONNECTOR)
    monkeypatch.delenv("COMMERCE_THOR_CONNECTOR_TOKEN")
    denied(503, module.require_commerce_thor_connector, request(PATHS[0]), CONNECTOR)


def test_thor_internal_auth_cannot_use_connector_token_without_identity():
    module = credentials()
    module.require_thor_internal_request(request("/internal/artifacts", token=INTERNAL, identity=None), INTERNAL)
    denied(403, module.require_thor_internal_request,
           request("/internal/artifacts", token=CONNECTOR, identity=None), CONNECTOR)
    denied(403, module.require_thor_internal_request,
           request("/internal/artifacts", token=INTERNAL), INTERNAL)


def test_platform_client_contains_no_commerce_owner_methods():
    from thor.platform.infra.service_client import PlatformClient
    for name in ("platform_tenant_id", "seller_shop_by_slug", "seller_shop_by_tenant", "ensure_platform_shop", "apply_seller_shop", "list_active_seller_shops"):
        assert not hasattr(PlatformClient, name), f"Commerce owns {name}"
    assert hasattr(PlatformClient, "record_usage")
    assert hasattr(PlatformClient, "resolve_agent_account")


def test_connector_endpoint_and_dependencies_are_registered():
    from thor.platform.api.routes_internal import router
    routes = {route.path: route for route in router.routes}
    assert PATHS[0] in routes, "A dedicated MCP assertion verification endpoint must exist"
    for path in PATHS:
        assert any(dependency.call.__name__ == "verify_agent_connector_or_internal"
                   for dependency in routes[path].dependant.dependencies)


@pytest.mark.parametrize("case,status", [
    ("valid", 200), ("human", 401), ("revoked", 401), ("inactive", 401), ("stale", 401),
    ("tampered", 401), ("expired", 401), ("long-lived", 401),
    ("redis-unavailable", 503), ("account-unavailable", 503),
])
def test_assertion_endpoint_verifies_thor_signature_and_live_agent_authority(monkeypatch, case, status):
    from thor.platform.api import routes_internal
    assert hasattr(routes_internal, "internal_verify_agent_assertion"), "Dedicated assertion verification must be implemented"
    from thor.core.config import settings
    from thor.security import jwt_keys
    monkeypatch.setattr(settings, "JWT_KEYS", {})
    monkeypatch.setattr(settings, "JWT_SECRET", "thor-test-signing-secret-00000000000001")
    monkeypatch.setattr(settings, "JWT_ACTIVE_KID", "test-kid")
    account = SimpleNamespace(id="a-1", tenant_id="t-1", role="member", scopes=["catalog:read"], active=True)

    class Session:
        async def scalar(self, query):
            if case == "account-unavailable":
                from sqlalchemy.exc import SQLAlchemyError
                raise SQLAlchemyError("account owner unavailable")
            return None if case == "inactive" else account

    class Redis:
        async def exists(self, key):
            if case == "redis-unavailable":
                from redis.exceptions import ConnectionError
                raise ConnectionError("revocation authority unavailable")
            return int(case == "revoked")

    async def get_db():
        yield Session()

    async def service_context(db):
        return None

    async def get_redis():
        return Redis()

    monkeypatch.setattr(routes_internal, "set_service_context", service_context)
    monkeypatch.setattr("thor.core.redis_client.get_redis", get_redis)
    token = jwt_keys.issue_access("a-1", "t-1", "member") if case == "human" else jwt_keys.issue_mcp_agent("a-1", "t-1", "member", ["catalog:read"])
    if case == "stale":
        account.scopes = ["order:write"]
    if case in {"tampered", "expired", "long-lived"}:
        import jwt
        claims = jwt.decode(token, options={"verify_signature": False})
        signing_key = settings.JWT_SECRET
        if case == "tampered":
            signing_key = "other-app-signing-credential"
        elif case == "expired":
            claims["iat"] -= 120
            claims["exp"] -= 120
        else:
            claims["exp"] += 300
        token = jwt.encode(claims, signing_key, algorithm="HS256", headers={"kid": "test-kid"})
    app = FastAPI()
    app.include_router(routes_internal.router)
    app.dependency_overrides[routes_internal.get_db] = get_db
    with TestClient(app) as client:
        response = client.post(PATHS[0], json={"token": token}, headers={"X-Internal-Token": CONNECTOR, "X-Service-Identity": "commerce-agent-connector"})
    assert response.status_code == status, response.text
    if status == 200:
        assert response.json()["typ"] == "mcp_agent"
        assert response.json()["sub"] == "a-1"
