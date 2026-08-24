"""3J connector-test authority seam and HTTP output-boundary tests."""

import httpx
import pytest
from fastapi import FastAPI

from agent.control_plane import api as agent_control
from agent.control_plane.runtime import ConnectorTestView
from app.api.deps import AuthContext, get_auth


def _app(*, authority=None, auth=None):
    app = FastAPI()
    app.include_router(agent_control.router)
    app.dependency_overrides[get_auth] = lambda: auth or AuthContext(
        user_id="admin-1", tenant_id="tenant-1", role="admin")
    if authority is not None:
        app.dependency_overrides[agent_control.get_connector_test_authority] = (
            lambda: authority)
    return app


def _body(**overrides):
    body = {
        "tenant_id": "tenant-1", "env": "sim", "application_id": "mapstore",
        "application_version": "1.0.0", "operation_scope": ["orders:read"],
        "idempotency_key": "probe-1",
    }
    body.update(overrides)
    return body


@pytest.mark.asyncio
async def test_connector_test_is_explicitly_unavailable_without_authority():
    app = _app()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as client:
        response = await client.post(
            "/v1/agent-control/connectors/orders-api/test",
            json=_body())
    assert response.status_code == 501
    assert "connector test authority" in response.text


@pytest.mark.asyncio
async def test_connector_test_forwards_exact_scope_and_returns_secret_free_view():
    calls = []

    def authority(**kwargs):
        calls.append(kwargs)
        return {
            "status": "healthy", "connector_id": "orders-api",
            "tenant_id": "tenant-1", "env": "sim", "application_id": "mapstore",
            "application_version": "1.0.0", "attempts": 2, "latency_ms": 12.5,
            "payload": {"token": "third-party-secret"},
            "secret_ref": "vault://must-not-return",
        }

    app = _app(authority=authority)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as client:
        response = await client.post(
            "/v1/agent-control/connectors/orders-api/test",
            json=_body())
    assert response.status_code == 200
    assert response.json() == {
        "status": "healthy", "connector_id": "orders-api",
        "tenant_id": "tenant-1", "env": "sim", "application_id": "mapstore",
        "application_version": "1.0.0", "attempts": 2,
        "latency_ms": 12.5, "error_code": None,
    }
    assert "third-party-secret" not in response.text
    assert "must-not-return" not in response.text
    assert calls[0] == {
        "connector_id": "orders-api", "tenant_id": "tenant-1", "env": "sim",
        "application_id": "mapstore", "application_version": "1.0.0",
        "operation_scope": ("orders:read",), "idempotency_key": "probe-1",
        "actor_id": "admin-1",
    }


@pytest.mark.asyncio
async def test_connector_test_requires_admin_and_rejects_cross_tenant_scope():
    calls = []
    app = _app(
        authority=lambda **kwargs: calls.append(kwargs) or ConnectorTestView(
            status="healthy", connector_id="orders-api", tenant_id="tenant-1",
            env="sim", application_id="mapstore", application_version="1.0.0"),
        auth=AuthContext(user_id="agent-1", tenant_id="tenant-1", role="viewer"),
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as client:
        denied = await client.post(
            "/v1/agent-control/connectors/orders-api/test", json=_body())
        cross_scope = await client.post(
            "/v1/agent-control/connectors/orders-api/test",
            json=_body(tenant_id="other-tenant"))
    assert denied.status_code == 403
    assert cross_scope.status_code == 403
    assert calls == []


@pytest.mark.asyncio
async def test_connector_test_authority_errors_are_generic_and_out_of_scope_fails_closed():
    def leaky(**kwargs):
        raise RuntimeError("secret_ref=vault://opaque credential=raw-token")

    app = _app(authority=leaky)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as client:
        failed = await client.post(
            "/v1/agent-control/connectors/orders-api/test", json=_body())
    assert failed.status_code == 500
    assert "vault://opaque" not in failed.text
    assert "raw-token" not in failed.text

    out_of_scope = _app(authority=lambda **kwargs: ConnectorTestView(
        status="healthy", connector_id="other-api", tenant_id="tenant-1",
        env="sim", application_id="mapstore", application_version="1.0.0"))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=out_of_scope),
                                 base_url="http://test") as client:
        rejected = await client.post(
            "/v1/agent-control/connectors/orders-api/test", json=_body())
    assert rejected.status_code == 422
    assert "other-api" not in rejected.text


@pytest.mark.asyncio
async def test_connector_test_mapping_requires_explicit_scope_receipt():
    app = _app(authority=lambda **kwargs: {
        "status": "healthy", "attempts": 1,
    })
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as client:
        response = await client.post(
            "/v1/agent-control/connectors/orders-api/test", json=_body())
    assert response.status_code == 422
    assert "secret" not in response.text.lower()


@pytest.mark.asyncio
async def test_connector_test_error_code_is_allowlisted_and_secret_free():
    common = {
        "connector_id": "orders-api", "tenant_id": "tenant-1", "env": "sim",
        "application_id": "mapstore", "application_version": "1.0.0",
    }
    app = _app(authority=lambda **kwargs: {
        **common, "status": "unhealthy", "error_code": "rawsecrettoken123",
    })
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as client:
        response = await client.post(
            "/v1/agent-control/connectors/orders-api/test", json=_body())
    assert response.status_code == 422
    assert "rawsecrettoken123" not in response.text


@pytest.mark.asyncio
async def test_connector_test_rejects_bool_metrics_and_invalid_operation_scope():
    common = {
        "connector_id": "orders-api", "tenant_id": "tenant-1", "env": "sim",
        "application_id": "mapstore", "application_version": "1.0.0",
    }
    app = _app(authority=lambda **kwargs: {
        **common, "status": "healthy", "attempts": True, "latency_ms": True,
    })
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as client:
        bool_metrics = await client.post(
            "/v1/agent-control/connectors/orders-api/test", json=_body())
        duplicate_scope = await client.post(
            "/v1/agent-control/connectors/orders-api/test",
            json=_body(operation_scope=["orders:read", "orders:read"]))
        empty_scope = await client.post(
            "/v1/agent-control/connectors/orders-api/test",
            json=_body(operation_scope=["  "]))
    assert bool_metrics.status_code == 422
    assert duplicate_scope.status_code == 422
    assert empty_scope.status_code == 422


@pytest.mark.asyncio
async def test_connector_test_validation_does_not_echo_unknown_credential_fields():
    app = _app()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as client:
        response = await client.post(
            "/v1/agent-control/connectors/orders-api/test",
            json=_body(token="raw-token-should-not-echo"))
    assert response.status_code == 422
    assert "raw-token-should-not-echo" not in response.text
    assert response.json() == {"detail": "connector test request is invalid"}
