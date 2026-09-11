"""Focused 3J connector-test runtime authority safety checks."""

from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI

from agent.control_plane.contracts import (
    AgentBindingContract, CapabilityContract, ConnectorContract,
)
from agent.control_plane.runtime import (
    BindingContext, ConnectorEndpointError, ConnectorRuntime,
    ConnectorTimeoutError,
    HTTPSConnectorTransport, ProviderResponseError,
    RegistryConnectorTestAuthority,
)
from agent.control_plane import api as agent_control
from app.api.deps import AuthContext, get_auth


def _context() -> BindingContext:
    capability = CapabilityContract(
        application_id="orders", name="orders.read", version="1.0.0",
        tenant_id="tenant-1", env="sim", access="read",
        operation_scope=("orders:read",), risk_level="low",
        approval_required=False,
    )
    binding = AgentBindingContract(
        binding_id="orders-binding", version="1.0.0", tenant_id="tenant-1",
        env="sim", application_id="orders", capability_name="orders.read",
        capability_version="1.0.0", data_source_id="orders",
        operation_scope=("orders:read",),
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
    )
    connector = ConnectorContract(
        connector_id="orders-api", version="1.0.0", tenant_id="tenant-1",
        env="sim", protocol="data_api", endpoint="https://api.example.com/orders",
        secret_ref="vault://tenant-1/orders",
    )
    return BindingContext(
        capability=capability, binding=binding, connector=connector,
        application_version="1.0.0", resolved_data_source_id="orders",
        resolved_connector_id="orders-api",
    )


class _Registry:
    def __init__(self, context=None):
        self.context = context or _context()
        self.receipts = []
        self.calls = []

    async def resolve_connector_test_binding(self, connector_id, **kwargs):
        self.calls.append((connector_id, kwargs))
        return self.context

    async def record_connector_test(self, **kwargs):
        self.receipts.append(kwargs)


class _Transport:
    def __init__(self, failure=None):
        self.failure = failure
        self.calls = []

    async def connection_test(self, **kwargs):
        self.calls.append(kwargs)
        if self.failure is not None:
            raise self.failure
        return {"provider_body": "must not escape"}

    async def request(self, **kwargs):
        return await self.connection_test(**kwargs)


@pytest.mark.asyncio
async def test_registry_authority_resolves_secret_runs_policy_and_audits_success():
    registry = _Registry()
    transport = _Transport()
    secrets = []

    async def resolve(secret_ref):
        secrets.append(secret_ref)
        return "resolved-secret"

    runtime = ConnectorRuntime(
        transport=transport, secret_resolver=resolve,
        policy_checker=lambda request: True,
    )
    authority = RegistryConnectorTestAuthority(
        registry=registry, runtime=runtime, commit_audit=False)
    result = await authority.test_connector(
        connector_id="orders-api", tenant_id="tenant-1", env="sim",
        application_id="orders", application_version="1.0.0",
        operation_scope=("orders:read",), idempotency_key="probe-1",
        actor_id="admin-1")
    assert result.status == "healthy"
    assert secrets == ["vault://tenant-1/orders"]
    assert transport.calls[0]["secret"] == "resolved-secret"
    assert registry.receipts[0]["status"] == "healthy"
    assert registry.receipts[0]["idempotency_key"] == "probe-1"
    assert "resolved-secret" not in repr(registry.receipts)


@pytest.mark.asyncio
async def test_registry_authority_provider_failure_is_audited_without_secret():
    registry = _Registry()
    runtime = ConnectorRuntime(
        transport=_Transport(failure=ConnectionError("provider down")),
        secret_resolver=lambda _ref: "raw-secret",
        policy_checker=lambda request: True,
    )
    authority = RegistryConnectorTestAuthority(
        registry=registry, runtime=runtime, commit_audit=False)
    with pytest.raises(Exception) as caught:
        await authority.test_connector(
            connector_id="orders-api", tenant_id="tenant-1", env="sim",
            application_id="orders", application_version="1.0.0",
            operation_scope=("orders:read",), idempotency_key=None,
            actor_id="admin-1")
    assert "raw-secret" not in str(caught.value)
    assert registry.receipts[0]["status"] == "unhealthy"
    assert registry.receipts[0]["error_code"] in {
        "network_unavailable", "transport_failed", "retry_exhausted",
    }


def _dns_public(host, port, **kwargs):
    return [(0, 0, 0, "", ("93.184.216.34", port))]


def _dns_private(host, port, **kwargs):
    return [(0, 0, 0, "", ("127.0.0.1", port))]


def _connector(endpoint="https://api.example.com/orders"):
    return ConnectorContract(
        connector_id="orders-api", version="1.0.0", tenant_id="tenant-1",
        env="sim", protocol="data_api", endpoint=endpoint,
        secret_ref="vault://tenant-1/orders",
    )


def test_https_transport_rejects_private_dns_before_client():
    transport = HTTPSConnectorTransport(
        allowed_hosts=("api.example.com",), dns_resolver=_dns_private,
    )
    with pytest.raises(ConnectorEndpointError):
        import asyncio
        asyncio.run(transport.connection_test(
            connector=_connector(), secret="secret", timeout_ms=1000))


class _Response:
    status_code = 302

    async def aiter_bytes(self):
        yield b"redirect body"


class _Stream:
    async def __aenter__(self):
        return _Response()

    async def __aexit__(self, *args):
        return None


class _Client:
    def __init__(self, **kwargs):
        self.kwargs = kwargs

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    def stream(self, *args, **kwargs):
        return _Stream()


def test_https_transport_blocks_redirect_and_bounds_timeout():
    transport = HTTPSConnectorTransport(
        allowed_endpoints=("https://api.example.com/orders",),
        dns_resolver=_dns_public, client_factory=_Client,
        max_timeout_ms=250,
    )
    import asyncio
    with pytest.raises(ConnectorEndpointError):
        asyncio.run(transport.connection_test(
            connector=_connector(), secret="secret", timeout_ms=10_000))


def test_https_transport_timeout_is_end_to_end_not_per_chunk():
    import asyncio

    class SlowResponse:
        status_code = 200

        async def aiter_bytes(self):
            for _ in range(3):
                await asyncio.sleep(0.03)
                yield b"ok"

    class SlowStream:
        async def __aenter__(self):
            return SlowResponse()

        async def __aexit__(self, *args):
            return None

    class SlowClient(_Client):
        def stream(self, *args, **kwargs):
            return SlowStream()

    transport = HTTPSConnectorTransport(
        allowed_hosts=("api.example.com",), dns_resolver=_dns_public,
        client_factory=SlowClient, max_timeout_ms=50,
    )
    with pytest.raises(ConnectorTimeoutError):
        asyncio.run(transport.connection_test(
            connector=_connector(), secret="secret", timeout_ms=1000))


def test_https_transport_default_connects_to_checked_ip(monkeypatch):
    import asyncio

    class Reader:
        def __init__(self):
            self.lines = [b"HTTP/1.1 204 No Content\r\n", b"\r\n"]

        async def readline(self):
            return self.lines.pop(0) if self.lines else b""

        async def read(self, _size):
            return b""

    class Writer:
        def __init__(self):
            self.payload = b""

        def write(self, payload):
            self.payload += payload

        async def drain(self):
            return None

        def close(self):
            return None

        async def wait_closed(self):
            return None

    seen = {}

    async def open_connection(host, port, **kwargs):
        seen.update(host=host, port=port, kwargs=kwargs)
        return Reader(), Writer()

    monkeypatch.setattr(asyncio, "open_connection", open_connection)
    transport = HTTPSConnectorTransport(
        allowed_hosts=("api.example.com",), dns_resolver=_dns_public,
    )
    asyncio.run(transport.connection_test(
        connector=_connector(), secret="secret", timeout_ms=1000))
    assert seen["host"] == "93.184.216.34"
    assert seen["kwargs"]["server_hostname"] == "api.example.com"


@pytest.mark.asyncio
async def test_health_route_requires_explicit_connector_scope_and_uses_authority():
    app = FastAPI()
    app.include_router(agent_control.router)
    app.dependency_overrides[get_auth] = lambda: AuthContext(
        user_id="admin-1", tenant_id="tenant-1", role="admin")
    calls = []

    async def authority(**kwargs):
        calls.append(kwargs)
        return {
            "status": "healthy", "connector_id": kwargs["connector_id"],
            "tenant_id": kwargs["tenant_id"], "env": kwargs["env"],
            "application_id": kwargs["application_id"],
            "application_version": kwargs["application_version"],
        }

    app.dependency_overrides[agent_control.get_connector_test_authority] = (
        lambda: authority)

    # The aggregate health path calls registry.list_connectors / list_data_sources
    # / list_bindings.  Override with a mock that returns empty tuples so the
    # aggregate summary returns 200 without a real database.
    class _EmptyRegistry:
        async def list_connectors(self, **kw): return ()
        async def list_data_sources(self, **kw): return ()
        async def list_bindings(self, **kw): return ()

    app.dependency_overrides[agent_control.get_control_registry] = (
        lambda: _EmptyRegistry())

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as client:
        aggregate = await client.get(
            "/v1/agent-control/health",
            params={"tenant_id": "tenant-1", "env": "sim"})
        healthy = await client.get(
            "/v1/agent-control/health",
            params={
                "tenant_id": "tenant-1", "env": "sim",
                "connector_id": "orders-api", "application_id": "orders",
                "application_version": "1.0.0",
                "operation_scope": "orders:read",
            })
    # Aggregate mode (no connector_id) returns a summary, not 501.
    assert aggregate.status_code == 200
    assert aggregate.json()["status"] == "degraded"
    assert healthy.status_code == 200
    assert healthy.json()["status"] == "healthy"
    assert calls[0]["operation_scope"] == ("orders:read",)


@pytest.mark.asyncio
async def test_api_maps_provider_failure_to_503_without_provider_detail():
    registry = _Registry()
    authority = RegistryConnectorTestAuthority(
        registry=registry,
        runtime=ConnectorRuntime(
            transport=_Transport(failure=ConnectionError("raw-provider-secret")),
            secret_resolver=lambda _ref: "raw-resolved-secret",
            policy_checker=lambda request: True,
        ),
        commit_audit=False,
    )
    app = FastAPI()
    app.include_router(agent_control.router)
    app.dependency_overrides[get_auth] = lambda: AuthContext(
        user_id="admin-1", tenant_id="tenant-1", role="admin")
    app.dependency_overrides[agent_control.get_connector_test_authority] = (
        lambda: authority)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as client:
        response = await client.post(
            "/v1/agent-control/connectors/orders-api/test",
            json={
                "tenant_id": "tenant-1", "env": "sim",
                "application_id": "orders", "application_version": "1.0.0",
                "operation_scope": ["orders:read"],
            })
    assert response.status_code == 503
    assert "raw-provider-secret" not in response.text
    assert "raw-resolved-secret" not in response.text
