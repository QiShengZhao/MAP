"""3J6-2/3J8 Agent Control Plane API smoke and security negatives."""

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute

from agent.control_plane.contracts import (
    AccessPolicyContract, ApplicationManifest, CapabilityContract, HealthSummary,
)
from agent.control_plane.policy import ApprovalEvidence, ControlPlanePolicy
from agent.control_plane import api as agent_control
from agent.control_plane.registry import (
    RegistryCompatibilityError, RegistryValidationError,
)
from app.api.deps import AuthContext, get_auth


def _manifest(tenant_id="tenant-1", env="sim"):
    capability = CapabilityContract(
        application_id="mapstore", name="orders.read", version="1.0.0",
        tenant_id=tenant_id, env=env, access="read",
        operation_scope=("orders:read",), risk_level="low",
        approval_required=False)
    return ApplicationManifest(
        application_id="mapstore", name="MAPstore", version="1.0.0",
        contract_version="1.0.0", tenant_id=tenant_id, env=env,
        capabilities=(capability,), health=HealthSummary(status="healthy"))


class _Registry:
    def __init__(self):
        self.audit_events = [SimpleNamespace(
            action="application.registered", entity_type="Application",
            entity_id="mapstore", tenant_id="tenant-1", env="sim",
            version="1.0.0", actor_id="admin", idempotency_key="r1",
            secret_ref_present=True,
            details={"secret_ref": "vault://must-not-leak", "count": 1})]

    async def register_application(self, manifest, **kwargs):
        return {"application_id": manifest.application_id,
                "tenant_id": manifest.tenant_id, "env": manifest.env,
                "version": manifest.version}

    async def discover_capabilities(self, **kwargs):
        return (SimpleNamespace(name="orders.read", version="1.0.0",
                                tenant_id=kwargs["tenant_id"],
                                env=kwargs["env"]),)

    async def register_data_source(self, source, **kwargs):
        return {"source_id": source.source_id, "tenant_id": source.tenant_id,
                "env": source.env, "access_mode": source.access_mode}


class _WiredRegistry(_Registry):
    def __init__(self):
        super().__init__()
        self.calls = []

    async def list_applications(self, **kwargs):
        self.calls.append(("list_applications", kwargs))
        return ({"application_id": "mapstore", **kwargs},)

    async def get_application(self, application_id, **kwargs):
        self.calls.append(("get_application", application_id, kwargs))
        return {"application_id": application_id, **kwargs}

    async def list_data_sources(self, **kwargs):
        self.calls.append(("list_data_sources", kwargs))
        return ({"source_id": "orders", **kwargs},)

    async def register_connector(self, connector, **kwargs):
        self.calls.append(("register_connector", connector, kwargs))
        return {"connector_id": connector.connector_id,
                "tenant_id": connector.tenant_id, "env": connector.env,
                "status": "active"}

    async def list_connectors(self, **kwargs):
        self.calls.append(("list_connectors", kwargs))
        return ({"connector_id": "erp", **kwargs, "status": "active"},)

    async def revoke_connector(self, connector_id, **kwargs):
        self.calls.append(("revoke_connector", connector_id, kwargs))
        return {"connector_id": connector_id, **kwargs, "status": "retired"}

    async def register_binding(self, binding, **kwargs):
        self.calls.append(("register_binding", binding, kwargs))
        return {"binding_id": binding.binding_id,
                "tenant_id": binding.tenant_id, "env": binding.env,
                "status": "active"}

    async def list_bindings(self, **kwargs):
        self.calls.append(("list_bindings", kwargs))
        return ({"binding_id": "b1", **kwargs, "status": "active"},)

    async def revoke_binding(self, binding_id, **kwargs):
        self.calls.append(("revoke_binding", binding_id, kwargs))
        return {"binding_id": binding_id, **kwargs, "status": "revoked"}

    async def register_access_policy(self, policy, **kwargs):
        self.calls.append(("register_access_policy", policy, kwargs))
        return {"policy_id": policy.policy_id, "application_id": policy.application_id,
                "tenant_id": policy.tenant_id, "env": policy.env, "status": "active"}

    async def list_access_policies(self, **kwargs):
        self.calls.append(("list_access_policies", kwargs))
        return ({"policy_id": "p1", **kwargs, "status": "active"},)

    async def revoke_access_policy(self, policy_id, **kwargs):
        self.calls.append(("revoke_access_policy", policy_id, kwargs))
        return {"policy_id": policy_id, **kwargs, "status": "retired"}


def _client(auth=None, registry=None, policy=None, resolver=None, *, audit=True):
    app = FastAPI()
    app.include_router(agent_control.router)
    auth = auth or AuthContext(user_id="admin-1", tenant_id="tenant-1",
                               role="admin")
    registry = registry or _Registry()
    app.dependency_overrides[get_auth] = lambda: auth
    app.dependency_overrides[agent_control.get_control_registry] = lambda: registry
    if audit:
        app.dependency_overrides[agent_control.get_audit_query] = (
            lambda: (lambda tenant_id, env: [
                event for event in registry.audit_events
                if event.tenant_id == tenant_id and event.env == env]))
    if policy is not None:
        app.dependency_overrides[agent_control.get_control_policy] = lambda: policy
    if resolver is not None:
        app.dependency_overrides[agent_control.get_approval_resolver] = lambda: resolver
    return app


def test_control_registry_uses_agent_control_logical_db_dependency():
    source = (Path(__file__).parents[2] / "agent/control_plane/api.py").read_text()
    assert "get_db_for(AGENT_CONTROL)" in source
    assert "Depends(get_db)" not in source
    dependency = __import__("inspect").signature(
        agent_control.get_control_registry).parameters["db"].default.dependency
    assert dependency.__name__ == "get_db_agent_control"


@pytest.mark.asyncio
async def test_openapi_and_application_registration_are_strict_and_secret_free():
    app = _client()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as client:
        schema = (await client.get("/openapi.json")).json()
        assert "/v1/agent-control/applications" in schema["paths"]
        body = {"tenant_id": "tenant-1", "env": "sim",
                "manifest": _manifest().model_dump(mode="json"),
                "idempotency_key": "req-1"}
        response = await client.post("/v1/agent-control/applications", json=body)
        assert response.status_code == 201
        assert "secret_ref" not in response.text
        body["unexpected"] = True
        assert (await client.post("/v1/agent-control/applications", json=body)).status_code == 422


@pytest.mark.asyncio
async def test_access_policy_routes_are_admin_scoped_and_registry_wired():
    registry = _WiredRegistry()
    app = _client(registry=registry)
    policy = AccessPolicyContract(
        policy_id="orders-policy", application_id="orders", tenant_id="tenant-1",
        env="sim", version="1.0.0", effect="allow",
        operation_scope=("orders:read",), resource_scope=(
            "connector_id:orders-api", "data_source_id:orders",
            "endpoint:https://api.example.test/orders/*", "operation:orders:read",
        ),
        approval_required=True, approval_role="tenant_admin",
        policy_json={"secret_ref": "vault://must-not-return"})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as client:
        response = await client.post("/v1/agent-control/access-policies", json={
            "tenant_id": "tenant-1", "env": "sim",
            "policy": policy.model_dump(mode="json"), "idempotency_key": "p-1"})
        assert response.status_code == 201
        assert "secret_ref" not in response.text
        listed = await client.get("/v1/agent-control/access-policies",
                                  params={"tenant_id": "tenant-1", "env": "sim"})
        assert listed.status_code == 200
        revoked = await client.post(
            "/v1/agent-control/access-policies/orders-policy/revoke",
            json={"tenant_id": "tenant-1", "env": "sim", "idempotency_key": "r-1"})
        assert revoked.status_code == 200
        assert [item[0] for item in registry.calls[-3:]] == [
            "register_access_policy", "list_access_policies", "revoke_access_policy"]
        denied = await client.get("/v1/agent-control/access-policies",
                                  params={"tenant_id": "other", "env": "sim"})
        assert denied.status_code == 403


@pytest.mark.asyncio
async def test_access_policy_inline_credentials_fail_closed_without_echo():
    app = _client(registry=_WiredRegistry())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as client:
        response = await client.post("/v1/agent-control/access-policies", json={
            "tenant_id": "tenant-1", "env": "sim", "idempotency_key": "p-secret",
            "policy": {
                "policy_id": "orders-policy", "application_id": "orders",
                "tenant_id": "tenant-1", "env": "sim", "version": "1.0.0",
                "effect": "allow", "operation_scope": ["orders:read"],
                "resource_scope": [
                    "connector_id:orders-api", "data_source_id:orders",
                    "endpoint:https://api.example.test/orders/*", "operation:orders:read",
                ], "approval_required": False,
                "policy_json": {"deep": [{"Authorization": "Bearer API-SECRET-XYZ"}]},
            },
        })
    assert response.status_code == 422
    assert "API-SECRET-XYZ" not in response.text
    assert "Bearer" not in response.text


@pytest.mark.asyncio
async def test_application_scope_and_capability_discovery_are_fail_closed():
    app = _client()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as client:
        body = {"tenant_id": "tenant-2", "env": "sim",
                "manifest": _manifest("tenant-2").model_dump(mode="json"),
                "idempotency_key": "req-2"}
        assert (await client.post("/v1/agent-control/applications", json=body)).status_code == 403
        response = await client.get(
            "/v1/agent-control/capabilities",
            params={"tenant_id": "tenant-1", "env": "sim",
                    "application_id": "mapstore"})
        assert response.status_code == 200
        assert response.json()["capabilities"][0]["name"] == "orders.read"
        assert (await client.get(
            "/v1/agent-control/capabilities",
            params={"tenant_id": "tenant-2", "env": "sim",
                    "application_id": "mapstore"})).status_code == 403


@pytest.mark.asyncio
async def test_application_data_source_connector_and_binding_routes_use_registry():
    registry = _WiredRegistry()
    app = _client(registry=registry)
    connector = {
        "connector_id": "erp", "version": "1.0.0",
        "tenant_id": "tenant-1", "env": "sim", "protocol": "data_api",
        "endpoint": "https://api.example.com/v1",
        "secret_ref": "vault://tenant-1/erp",
    }
    binding = {
        "binding_id": "b1", "version": "1.0.0", "tenant_id": "tenant-1",
        "env": "sim", "application_id": "mapstore",
        "capability_name": "orders.read", "capability_version": "1.0.0",
        "data_source_id": "orders", "operation_scope": ["orders:read"],
        "expires_at": "2030-01-01T00:00:00Z",
    }
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as client:
        params = {"tenant_id": "tenant-1", "env": "sim"}
        assert (await client.get("/v1/agent-control/applications",
                                 params=params)).status_code == 200
        assert (await client.get("/v1/agent-control/applications/mapstore",
                                 params=params)).status_code == 200
        assert (await client.get("/v1/agent-control/data-sources",
                                 params=params)).status_code == 200
        assert (await client.post("/v1/agent-control/connectors",
                                  json={**params, "connector": connector,
                                        "idempotency_key": "c1"})).status_code == 201
        assert (await client.get("/v1/agent-control/connectors",
                                 params=params)).status_code == 200
        assert (await client.post(
            "/v1/agent-control/connectors/erp/revoke",
            json={**params, "idempotency_key": "cr1"})).status_code == 200
        assert (await client.post("/v1/agent-control/bindings",
                                  json={**params, "binding": binding,
                                        "idempotency_key": "b1"})).status_code == 201
        assert (await client.get("/v1/agent-control/bindings",
                                 params=params)).status_code == 200
        assert (await client.post(
            "/v1/agent-control/bindings/b1/revoke",
            json={**params, "idempotency_key": "br1"})).status_code == 200
        assert "vault://tenant-1/erp" not in (await client.get(
            "/v1/agent-control/connectors", params=params)).text
    names = [item[0] for item in registry.calls]
    assert names == [
        "list_applications", "get_application", "list_data_sources",
        "register_connector", "list_connectors", "revoke_connector",
        "register_binding", "list_bindings", "revoke_binding", "list_connectors",
    ]


@pytest.mark.asyncio
async def test_registry_error_messages_cannot_leak_secret_ref():
    class _LeakyRegistry(_WiredRegistry):
        async def register_connector(self, *_args, **_kwargs):
            raise RegistryValidationError("secret_ref=vault://must-not-leak")

    app = _client(registry=_LeakyRegistry())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as client:
        response = await client.post("/v1/agent-control/connectors", json={
            "tenant_id": "tenant-1", "env": "sim", "idempotency_key": "c1",
            "connector": {
                "connector_id": "erp", "version": "1.0.0",
                "tenant_id": "tenant-1", "env": "sim", "protocol": "data_api",
                "endpoint": "https://api.example.com/v1",
                "secret_ref": "vault://tenant-1/erp",
            }})
    assert response.status_code == 422
    assert "vault://must-not-leak" not in response.text
    assert "[REDACTED]" not in response.text


@pytest.mark.asyncio
async def test_application_version_conflict_maps_to_http_409():
    class _ConflictRegistry(_Registry):
        async def register_application(self, *_args, **_kwargs):
            raise RegistryCompatibilityError("application version is older")

    app = _client(registry=_ConflictRegistry())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as client:
        response = await client.post("/v1/agent-control/applications", json={
            "tenant_id": "tenant-1", "env": "sim",
            "manifest": _manifest().model_dump(mode="json"),
            "idempotency_key": "app-v1"})
    assert response.status_code == 409


@pytest.mark.asyncio
async def test_data_source_inline_credential_unknown_fields_and_audit_redaction():
    app = _client()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as client:
        source = {
            "source_id": "orders", "version": "1.0.0",
            "tenant_id": "tenant-1", "env": "sim", "protocol": "data_api",
            "endpoint": "https://api.example.com/orders",
            "data_classification": "confidential", "secret_ref": "vault://orders",
            "table_allowlist": ["orders"], "access_mode": "read_only",
        }
        response = await client.post("/v1/agent-control/data-sources", json={
            "tenant_id": "tenant-1", "env": "sim", "source": source,
            "idempotency_key": "ds-1"})
        assert response.status_code == 201
        assert "vault://orders" not in response.text
        source["token"] = "raw-token"
        assert (await client.post("/v1/agent-control/data-sources", json={
            "tenant_id": "tenant-1", "env": "sim", "source": source,
            "idempotency_key": "ds-2"})).status_code == 422
        audit = await client.get("/v1/agent-control/audit",
                                 params={"tenant_id": "tenant-1", "env": "sim"})
        assert audit.status_code == 200
        assert "vault://must-not-leak" not in audit.text
        assert audit.json()["events"][0]["secret_ref_present"] is True


@pytest.mark.asyncio
async def test_authorization_requires_declared_policy_and_write_idempotency():
    policy = ControlPlanePolicy([_manifest().capabilities[0]])
    app = _client(policy=policy)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as client:
        read = await client.post("/v1/agent-control/capabilities/authorize", json={
            "tenant_id": "tenant-1", "env": "sim", "application_id": "mapstore",
            "capability": "orders.read", "operation_scope": ["orders:read"]})
        assert read.status_code == 200
        write = await client.post("/v1/agent-control/capabilities/authorize", json={
            "tenant_id": "tenant-1", "env": "sim", "application_id": "mapstore",
            "capability": "orders.write", "operation_scope": ["orders:write"],
            "access": "write"})
        assert write.status_code == 422


@pytest.mark.asyncio
async def test_unconfigured_authority_providers_and_untrusted_agent_prod_fail_closed():
    app = _client(audit=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as client:
        request = {"tenant_id": "tenant-1", "env": "sim",
                   "application_id": "mapstore", "capability": "orders.read",
                   "operation_scope": ["orders:read"]}
        assert (await client.post("/v1/agent-control/capabilities/authorize",
                                  json=request)).status_code == 501
        assert (await client.get("/v1/agent-control/audit",
                                 params={"tenant_id": "tenant-1", "env": "sim"})).status_code == 501
    agent_app = _client(auth=AuthContext(
        user_id="agent-1", tenant_id="tenant-1", role="admin",
        actor_kind="agent"))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=agent_app),
                                 base_url="http://test") as client:
        assert (await client.get(
            "/v1/agent-control/capabilities",
            params={"tenant_id": "tenant-1", "env": "prod",
                    "application_id": "mapstore"})).status_code == 403


@pytest.mark.asyncio
async def test_write_approval_is_resolved_by_trusted_provider_not_http_fields():
    capability = CapabilityContract(
        application_id="mapstore", name="orders.write", version="1.0.0",
        tenant_id="tenant-1", env="sim", access="write",
        operation_scope=("orders:write",), risk_level="high",
        approval_required=True, approval_role="tenant_admin",
        idempotency_key="write")
    policy = ControlPlanePolicy([capability])
    evidence = ApprovalEvidence(
        approval_ref="apr-1", approver_id="tenant-admin", role="tenant_admin",
        tenant_id="tenant-1", env="sim", granted=True)
    app = _client(policy=policy,
                  resolver=lambda ref, tenant, env: evidence)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as client:
        response = await client.post("/v1/agent-control/capabilities/authorize", json={
            "tenant_id": "tenant-1", "env": "sim", "application_id": "mapstore",
            "capability": "orders.write", "operation_scope": ["orders:write"],
            "access": "write", "risk_level": "high", "approval_required": True,
            "approval_ref": "apr-1", "idempotency_key": "request-1"})
        assert response.status_code == 200
        # Supplying approver fields in JSON is not a supported schema.
        response = await client.post("/v1/agent-control/capabilities/authorize", json={
            "tenant_id": "tenant-1", "env": "sim", "application_id": "mapstore",
            "capability": "orders.write", "operation_scope": ["orders:write"],
            "access": "write", "risk_level": "high", "approval_required": True,
            "approval_ref": "apr-1", "idempotency_key": "request-2",
            "approver_id": "forged", "role": "tenant_admin"})
        assert response.status_code == 422


@pytest.mark.asyncio
async def test_audit_provider_cross_scope_event_fails_closed():
    app = _client(audit=False)
    malicious = SimpleNamespace(
        action="leak", entity_type="Application", entity_id="other",
        tenant_id="tenant-2", env="sim", version="1", actor_id="x",
        idempotency_key="", secret_ref_present=False, details={})
    app.dependency_overrides[agent_control.get_audit_query] = (
        lambda: lambda tenant_id, env: [malicious])
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as client:
        response = await client.get(
            "/v1/agent-control/audit",
            params={"tenant_id": "tenant-1", "env": "sim"})
        assert response.status_code == 500


@pytest.mark.asyncio
async def test_binding_connector_and_health_gaps_are_explicit_501():
    app = _client()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as client:
        for path, body in (
            ("/v1/agent-control/connectors", {
                "tenant_id": "tenant-1", "env": "sim", "idempotency_key": "c1",
                "connector": {"connector_id": "c1", "version": "1.0.0",
                               "tenant_id": "tenant-1", "env": "sim",
                               "protocol": "data_api", "endpoint": "https://api.example.com"}}),
            ("/v1/agent-control/bindings", {
                "tenant_id": "tenant-1", "env": "sim", "idempotency_key": "b1",
                "binding": {"binding_id": "b1", "version": "1.0.0",
                             "tenant_id": "tenant-1", "env": "sim",
                             "application_id": "mapstore", "capability_name": "orders.read",
                             "capability_version": "1.0.0", "data_source_id": "orders",
                             "operation_scope": ["orders:read"],
                             "expires_at": "2030-01-01T00:00:00Z"}}),
        ):
            assert (await client.post(path, json=body)).status_code == 501
        assert (await client.get("/v1/agent-control/health",
                                 params={"tenant_id": "tenant-1", "env": "sim"})).status_code == 501
