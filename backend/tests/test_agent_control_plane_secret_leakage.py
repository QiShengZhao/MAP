"""3J8 output-boundary checks for secret-free control-plane serialization.

These tests inspect concrete DTO/event/error/OpenAPI/Console output surfaces;
they intentionally do not grep fixture source for words that are themselves
used to test redaction.
"""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from thor.control_plane import api as control_api
from thor.control_plane.contracts import (
    AgentBindingContract,
    CapabilityContract,
    ConnectorContract,
)
from thor.control_plane.policy import PolicyEvent, redact_event_payload
from thor.control_plane.registry import (
    ApplicationView,
    BindingView,
    ConnectorView,
    DataSourceView,
    RegistryAuditEvent,
)
from thor.control_plane.runtime import (
    AuthorizationRuntimeError,
    BindingContext,
    ConnectorRuntime,
    SecretResolutionError,
)


MARKER = "known-secret-marker-3j8"


def _capability() -> CapabilityContract:
    return CapabilityContract(
        application_id="orders", name="orders.read", version="1.0.0",
        tenant_id="tenant-1", env="sim", access="read",
        operation_scope=("orders:read",), risk_level="low",
        approval_required=False)


def _binding() -> AgentBindingContract:
    return AgentBindingContract(
        binding_id="binding-1", version="1.0.0", tenant_id="tenant-1", env="sim",
        application_id="orders", capability_name="orders.read",
        capability_version="1.0.0", data_source_id="orders",
        operation_scope=("orders:read",),
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1))


def _connector() -> ConnectorContract:
    return ConnectorContract(
        connector_id="orders-api", version="1.0.0", tenant_id="tenant-1",
        env="sim", protocol="data_api", endpoint="https://api.example.com/orders",
        secret_ref="vault://tenant-1/orders")


def _context() -> BindingContext:
    return BindingContext(
        capability=_capability(), binding=_binding(), connector=_connector(),
        application_version="2.0.0", resolved_data_source_id="orders",
        resolved_connector_id="orders-api")


def test_registry_views_and_audit_public_serialization_have_no_secret_value():
    connector = ConnectorView(
        id="c1", connector_id="orders-api", version="1.0.0",
        tenant_id="tenant-1", env="sim", protocol="data_api",
        endpoint="https://api.example.com/orders", status="active")
    source = DataSourceView(
        id="s1", source_id="orders", version="1.0.0", tenant_id="tenant-1",
        env="sim", protocol="data_api", endpoint="https://api.example.com/orders",
        schema_allowlist=(), table_allowlist=("orders",), field_allowlist=(),
        data_classification="confidential", access_mode="read_only", status="active")
    binding = BindingView(
        id="b1", binding_id="binding-1", version="1.0.0", tenant_id="tenant-1",
        env="sim", application_id="orders", capability_name="orders.read",
        capability_version="1.0.0", data_source_id="orders",
        operation_scope=("orders:read",),
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        approval_ref_present=False, revoked=False, status="active")
    application = ApplicationView(
        id="a1", application_id="orders", name="Orders", version="1.0.0",
        contract_version="1.0.0", tenant_id="tenant-1", env="sim", status="active",
        health_status="healthy", capabilities=(), connectors=(connector,))
    event = RegistryAuditEvent(
        action="connector.registered", entity_type="Connector", entity_id="c1",
        tenant_id="tenant-1", env="sim", version="1.0.0",
        details={"secret_ref": f"vault://{MARKER}", "nested": {"token": MARKER}})
    public = control_api._audit_public(event)
    serialized = json.dumps({
        "views": [connector, source, binding, application], "audit": public},
        default=lambda value: value.__dict__ if hasattr(value, "__dict__") else str(value))
    assert MARKER not in serialized
    assert not hasattr(connector, "secret_ref")
    assert "secret_ref_present" in json.dumps(public)


def test_policy_event_redaction_is_recursive_and_scope_safe():
    payload = {
        "safe": "ok", "secret_ref": MARKER,
        "nested": {"Authorization": MARKER, "ACCESS-TOKEN": MARKER},
        "items": [{"api_key": MARKER}],
    }
    redacted = redact_event_payload(payload)
    event = PolicyEvent(
        event_type="audit", action="test", outcome="allowed", actor_id="a",
        tenant_id="tenant-1", env="sim", payload=redacted)
    assert MARKER not in repr(event)
    assert redacted["safe"] == "ok"
    text = redact_event_payload(
        "endpoint=https://user:pass@example.com token=known-secret-marker-3j8 "
        "Authorization: Bearer known-secret-marker-3j8")
    assert MARKER not in text
    assert "user:pass@example.com" not in text


@pytest.mark.asyncio
async def test_runtime_authorization_and_secret_errors_do_not_echo_values():
    class Transport:
        async def request(self, **_kwargs):
            return {"ok": True}

    class Secrets:
        async def resolve(self, _ref):
            raise RuntimeError(MARKER)

    runtime = ConnectorRuntime(
        transport=Transport(), secret_resolver=Secrets(),
        policy_checker=lambda _request: True)
    context = _context()
    with pytest.raises(AuthorizationRuntimeError) as denied:
        await runtime.invoke(
            binding=context, capability=context.capability, connector=context.connector,
            tenant_id="tenant-1", env="sim",
            operation="read", operation_scope=("orders:read",),
            application_version="2.0.0",
            payload={"nested": {"token": MARKER}})
    assert MARKER not in str(denied.value)
    with pytest.raises(SecretResolutionError) as resolution:
        await runtime.invoke(
            binding=context, capability=context.capability, connector=context.connector,
            tenant_id="tenant-1", env="sim",
            operation="read", operation_scope=("orders:read",),
            application_version="2.0.0", payload={"safe": "value"})
    assert MARKER not in str(resolution.value)


@pytest.mark.asyncio
async def test_openapi_and_console_output_surfaces_are_secret_safe():
    app = FastAPI()
    app.include_router(control_api.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as client:
        schema = (await client.get("/openapi.json")).json()
    schema_text = json.dumps(schema)
    assert MARKER not in schema_text
    assert "secret_ref" in schema_text
    for field in ('"password"', '"api_key"', '"private_key"', '"client_secret"'):
        assert field not in schema_text

    console_root = Path(__file__).parents[2] / "thor/webfront/apps/agent-console"
    source = "\n".join((console_root / path).read_text()
                        for path in ("src/api.ts", "src/redaction.ts", "src/App.tsx"))
    assert MARKER not in source
    assert "/v1/agent-control" in source
    assert "DATABASE_URL" not in source
    assert "sqlalchemy" not in source.lower()
    assert "secret_ref" in source
