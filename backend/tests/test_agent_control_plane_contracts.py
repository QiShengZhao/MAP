"""3J0 contract and security-boundary tests.

These tests intentionally exercise DTO construction without a database: the
wire contract must reject unsafe shapes before a registry or connector exists.
"""
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

from thor.control_plane.contracts import (
    AgentBindingContract,
    ApplicationManifest,
    CapabilityContract,
    ConnectorContract,
    ContractValidationError,
    DataSourceContract,
    assert_binding_allowed,
)


def _capability(**overrides):
    payload = {
        "application_id": "mapstore",
        "name": "commerce.catalog.read",
        "version": "1.0.0",
        "tenant_id": "tenant-1",
        "env": "sim",
        "access": "read",
        "operation_scope": ("catalog:read",),
        "risk_level": "low",
        "approval_required": False,
    }
    payload.update(overrides)
    return payload


def _connector(**overrides):
    payload = {
        "connector_id": "catalog-data-api",
        "version": "1.0.0",
        "tenant_id": "tenant-1",
        "env": "sim",
        "protocol": "data_api",
        "endpoint": "https://agent.example.test/v1/data",
        "secret_ref": "vault://map/tenant-1/catalog",
    }
    payload.update(overrides)
    return payload


def _binding(**overrides):
    payload = {
        "binding_id": "binding-1",
        "version": "1.0.0",
        "tenant_id": "tenant-1",
        "env": "sim",
        "application_id": "mapstore",
        "capability_name": "commerce.catalog.read",
        "capability_version": "1.0.0",
        "data_source_id": "catalog",
        "operation_scope": ("catalog:read",),
        "expires_at": datetime.now(timezone.utc) + timedelta(hours=1),
    }
    payload.update(overrides)
    return payload


def test_unknown_manifest_and_contract_fields_fail_loud():
    with pytest.raises(ValidationError):
        ApplicationManifest(
            application_id="mapstore",
            name="MAPstore",
            version="1.0.0",
            contract_version="1.0",
            tenant_id="tenant-1",
            env="sim",
            capabilities=[_capability()],
            future_policy_knob="allow-all",  # must not be silently ignored
        )


@pytest.mark.parametrize("field", ("version", "tenant_id", "env"))
def test_manifest_context_fields_are_required(field):
    payload = {
        "application_id": "mapstore",
        "name": "MAPstore",
        "version": "1.0.0",
        "contract_version": "1.0",
        "tenant_id": "tenant-1",
        "env": "sim",
        "capabilities": [_capability()],
    }
    payload.pop(field)
    with pytest.raises(ValidationError):
        ApplicationManifest(**payload)


def test_manifest_requires_nested_tenant_and_environment_alignment():
    with pytest.raises(ValidationError):
        ApplicationManifest(
            application_id="mapstore",
            name="MAPstore",
            version="1.0.0",
            contract_version="1.0",
            tenant_id="tenant-1",
            env="prod",
            capabilities=[_capability()],  # sim/tenant-1, manifest is prod
        )


def test_connector_rejects_inline_secret_and_url_credentials():
    with pytest.raises(ValidationError, match="inline credential"):
        ConnectorContract(**_connector(token="raw-token"))
    with pytest.raises(ValidationError, match="username or password"):
        ConnectorContract(**_connector(endpoint="https://user:pass@example.test"))


@pytest.mark.parametrize(
    "secret_ref",
    (
        "https://user:password@example.test/secret",
        "vault://tenant-1/orders?token=raw-token",
        "vault://tenant-1/orders?password=raw-password",
        "vault://tenant-1/orders?secret=raw-secret",
        "vault://tenant-1/orders?signature=raw-signature",
        "vault://tenant-1/orders?api_key=raw-key",
        "vault://tenant-1/orders?access_token=raw-token",
        "vault://tenant-1/orders?X-Amz-Credential=raw-key",
        "vault://tenant-1/orders#token=raw-token",
        "vault://tenant-1/orders#token:raw-token",
        "Bearer raw-token",
        "token=raw-token",
        "secret: raw-secret",
    ),
)
def test_secret_ref_rejects_embedded_credentials_and_sensitive_query(secret_ref):
    with pytest.raises(ValidationError, match="secret_ref|credential|userinfo"):
        ConnectorContract(**_connector(secret_ref=secret_ref))
    with pytest.raises(ValidationError, match="secret_ref|credential|userinfo"):
        DataSourceContract(
            source_id="catalog",
            version="1.0.0",
            tenant_id="tenant-1",
            env="prod",
            protocol="data_api",
            endpoint="https://agent.example.test/v1/data",
            data_classification="internal",
            secret_ref=secret_ref,
        )


def test_data_source_accepts_only_secret_reference():
    source = DataSourceContract(
        source_id="catalog",
        version="1.0.0",
        tenant_id="tenant-1",
        env="prod",
        protocol="data_api",
        endpoint="https://agent.example.test/v1/data",
        table_allowlist=("products",),
        data_classification="internal",
        secret_ref="secret://map/catalog",
    )
    assert source.secret_ref == "secret://map/catalog"
    assert DataSourceContract(
        source_id="catalog",
        version="1.0.0",
        tenant_id="tenant-1",
        env="prod",
        protocol="data_api",
        endpoint="https://agent.example.test/v1/data",
        data_classification="internal",
        secret_ref="vault://tenant-1/catalog?version=1",
    ).secret_ref == "vault://tenant-1/catalog?version=1"
    with pytest.raises(ValidationError, match="inline credential"):
        DataSourceContract(
            source_id="catalog",
            version="1.0.0",
            tenant_id="tenant-1",
            env="prod",
            protocol="data_api",
            endpoint="https://agent.example.test/v1/data",
            data_classification="internal",
            password="should-never-be-stored",
        )


def test_data_source_protocol_cannot_hide_an_implicit_endpoint():
    with pytest.raises(ValidationError, match="requires endpoint"):
        DataSourceContract(
            source_id="catalog",
            version="1.0.0",
            tenant_id="tenant-1",
            env="sim",
            protocol="data_api",
            data_classification="internal",
        )


def test_write_capability_requires_idempotency_and_explicit_approval_semantics():
    with pytest.raises(ValidationError, match="idempotency_key"):
        CapabilityContract(**_capability(access="write"))
    with pytest.raises(ValidationError, match="high/critical"):
        CapabilityContract(
            **_capability(
                access="write",
                idempotency_key="{tenant_id}:{request_id}",
                risk_level="critical",
                approval_required=False,
            )
        )
    capability = CapabilityContract(
        **_capability(
            access="write",
            idempotency_key="{tenant_id}:{request_id}",
            risk_level="high",
            approval_required=True,
            approval_role="tenant_admin",
        )
    )
    assert capability.approval_required is True


def test_binding_scope_tenant_env_version_and_revoke_are_checked_on_every_call():
    capability = CapabilityContract(**_capability())
    binding = AgentBindingContract(**_binding())
    assert_binding_allowed(capability, binding)

    with pytest.raises(ContractValidationError, match="tenant_id"):
        assert_binding_allowed(
            capability,
            AgentBindingContract(**_binding(tenant_id="other-tenant")),
        )
    with pytest.raises(ContractValidationError, match="application_id"):
        assert_binding_allowed(
            capability,
            AgentBindingContract(**_binding(application_id="mapquant")),
        )
    with pytest.raises(ContractValidationError, match="scope"):
        assert_binding_allowed(
            capability,
            AgentBindingContract(**_binding(operation_scope=("catalog:write",))),
        )
    with pytest.raises(ContractValidationError, match="revoked"):
        assert_binding_allowed(capability, AgentBindingContract(**_binding(revoked=True)))


def test_write_binding_requires_approval_evidence():
    capability = CapabilityContract(
        **_capability(
            access="write",
            operation_scope=("catalog:update",),
            risk_level="medium",
            approval_required=True,
            approval_role="tenant_admin",
            idempotency_key="{tenant_id}:{request_id}",
        )
    )
    binding = AgentBindingContract(
        **_binding(
            capability_name=capability.name,
            capability_version=capability.version,
            operation_scope=("catalog:update",),
        )
    )
    with pytest.raises(ContractValidationError, match="approval_ref"):
        assert_binding_allowed(capability, binding)
    assert_binding_allowed(capability, binding, approval_ref="approval-123")


def test_non_agent_applications_do_not_import_control_plane_orm_or_storage():
    """3J0 boundary: other authorities consume Agent API, never its ORM.

    The contract package itself is safe to import from an adapter; a future
    registry ORM must remain private to the Agent service.  This test guards
    against accidentally adding a cross-service persistence dependency while
    the API surface is still being built.
    """
    repo_root = Path(__file__).resolve().parents[2]
    for relative in ("thor/platform/api", "MAPstore"):
        source_root = repo_root / relative
        for path in source_root.rglob("*.py"):
            source = path.read_text(encoding="utf-8")
            assert "agent_control" not in source, path
            assert "thor.control_plane" not in source, path
