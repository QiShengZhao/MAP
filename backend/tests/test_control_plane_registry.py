"""3J1/3J2 registry service tests (no API or connector runtime)."""
from datetime import datetime, timezone

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select

from agent.control_plane.contracts import (
    ApplicationManifest, CapabilityContract, ConnectorContract,
    DataSourceContract, HealthSummary,
)
from agent.control_plane.registry import (
    ControlPlaneRegistry, RegistryCompatibilityError, RegistryEndpointError,
    RegistryScopeError, RegistryValidationError,
)
from app.domain.agent_control_models import (
    Application, Capability, Connector, DataSource,
)


def _manifest(application_id: str, *, version: str = "1.0.0",
              health: str = "healthy", dependency: bool = False,
              env: str = "sim", tenant_id: str = "tenant-1") -> ApplicationManifest:
    schema = {"depends_on": ["missing.capability"]} if dependency else {}
    capability = CapabilityContract(
        application_id=application_id, name="orders.read", version=version,
        tenant_id=tenant_id, env=env, access="read",
        operation_scope=("orders:read",), risk_level="low",
        approval_required=False, input_schema=schema)
    catalog = CapabilityContract(
        application_id=application_id, name="catalog.read", version=version,
        tenant_id=tenant_id, env=env, access="read",
        operation_scope=("catalog:read",), risk_level="low",
        approval_required=False)
    if not dependency:
        capabilities = (capability,)
    else:
        capabilities = (capability, catalog)
    connector = ConnectorContract(
        connector_id=f"{application_id}-api", version=version,
        tenant_id=tenant_id, env=env, protocol="data_api",
        endpoint="https://api.example.com/v1/data",
        secret_ref=f"vault://{tenant_id}/{application_id}")
    return ApplicationManifest(
        application_id=application_id, name=application_id.title(),
        version=version, contract_version="1.0.0", tenant_id=tenant_id,
        env=env, capabilities=capabilities,
        connector_packs=(connector,),
        health=HealthSummary(status=health, last_heartbeat_at=datetime.now(timezone.utc)),
        compatible_agent_versions=("agent-1",))


def _source(*, source_id="orders", endpoint="https://api.example.com/v1/orders",
            secret_ref="vault://tenant-1/orders", **overrides):
    values = dict(
        source_id=source_id, version="1.0.0", tenant_id="tenant-1", env="sim",
        protocol="data_api", endpoint=endpoint,
        data_classification="confidential", secret_ref=secret_ref,
        access_mode="read_only", table_allowlist=("orders",),
    )
    values.update(overrides)
    return DataSourceContract(**values)


async def test_mock_mapstore_quant_industrial_manifests_register_without_secret_leak(
        db_session):
    service = ControlPlaneRegistry(db_session)
    for application_id in ("mapstore", "mapquant", "mapindustrial"):
        result = await service.register_application(
            _manifest(application_id), actor_id="admin-1")
        assert result.application_id == application_id
        assert result.tenant_id == "tenant-1" and result.env == "sim"
        assert all(not hasattr(item, "secret_ref") for item in result.connectors)

    connector = await db_session.scalar(select(Connector).where(
        Connector.connector_id == "mapstore-api"))
    assert connector.secret_ref == "vault://tenant-1/mapstore"
    assert "vault://tenant-1/mapstore" not in connector.config
    assert all(event.secret_ref_present is False for event in service.audit_events)


async def test_application_registration_is_idempotent_and_flush_only(db_session):
    service = ControlPlaneRegistry(db_session)
    manifest = _manifest("mapstore")
    first = await service.register_application(manifest, idempotency_key="req-1")
    second = await service.register_application(manifest, idempotency_key="req-1")
    assert first.id == second.id
    assert await db_session.scalar(select(func.count(Application.id))) == 1
    assert len(service.audit_events) == 1
    assert service.audit_events[0].idempotency_key == "req-1"
    # The service never commits; caller owns the transaction boundary.
    await db_session.rollback()
    assert await db_session.scalar(select(func.count(Application.id))) == 0


async def test_application_idempotency_prechecks_conflicts_and_preserves_upgrade_history(
        db_session):
    service = ControlPlaneRegistry(db_session)
    manifest = _manifest("mapstore")
    await service.register_application(manifest, idempotency_key="req-1")
    with pytest.raises(RegistryValidationError, match="idempotency"):
        await service.register_application(
            _manifest("mapstore", health="degraded"), idempotency_key="req-1")
    row = await db_session.scalar(select(Application).where(
        Application.application_id == "mapstore"))
    assert row.version == "1.0.0"
    await service.register_application(
        _manifest("mapstore", version="1.1.0"), idempotency_key="req-2")
    assert set(row.lineage["idempotency_fingerprints"]) == {"req-1", "req-2"}


async def test_application_registration_enforces_requested_scope(db_session):
    service = ControlPlaneRegistry(db_session)
    with pytest.raises(RegistryScopeError):
        await service.register_application(
            _manifest("mapstore"), tenant_id="other", env="sim")


async def test_application_and_data_source_reads_are_scoped_and_secret_free(db_session):
    service = ControlPlaneRegistry(db_session)
    await service.register_application(_manifest("mapstore"))
    await service.register_application(
        _manifest("other", tenant_id="tenant-2"))
    await service.register_data_source(_source())
    await service.register_data_source(_source(
        source_id="other", tenant_id="tenant-2",
        secret_ref="vault://tenant-2/other"))

    applications = await service.list_applications(
        tenant_id="tenant-1", env="sim")
    assert [item.application_id for item in applications] == ["mapstore"]
    assert applications[0].tenant_id == "tenant-1"
    assert not hasattr(applications[0], "secret_ref")
    fetched = await service.get_application(
        "mapstore", tenant_id="tenant-1", env="sim")
    assert fetched.application_id == "mapstore"

    sources = await service.list_data_sources(tenant_id="tenant-1", env="sim")
    assert [item.source_id for item in sources] == ["orders"]
    assert not hasattr(sources[0], "secret_ref")
    with pytest.raises(RegistryValidationError, match="tenant/env"):
        await service.get_application("other", tenant_id="tenant-1", env="sim")


async def test_data_source_idempotency_prechecks_and_preserves_upgrade_history(db_session):
    service = ControlPlaneRegistry(db_session)
    source = _source()
    first = await service.register_data_source(source, idempotency_key="ds-1")
    second = await service.register_data_source(source, idempotency_key="ds-1")
    assert first.id == second.id
    assert len(service.audit_events) == 1
    with pytest.raises(RegistryValidationError, match="idempotency"):
        await service.register_data_source(
            _source(endpoint="https://api.example.com/v1/changed"),
            idempotency_key="ds-1")
    await service.register_data_source(
        _source(version="1.1.0"), idempotency_key="ds-2")
    row = await db_session.scalar(select(DataSource).where(
        DataSource.source_id == "orders"))
    assert set(row.lineage["idempotency_fingerprints"]) == {"ds-1", "ds-2"}


async def test_connector_revocation_accepts_scoped_idempotency(db_session):
    service = ControlPlaneRegistry(db_session)
    connector = ConnectorContract(
        connector_id="erp", version="1.0.0", tenant_id="tenant-1", env="sim",
        protocol="data_api", endpoint="https://api.example.com/v1",
        secret_ref="vault://tenant-1/erp")
    await service.register_connector(connector, idempotency_key="register-1")
    first = await service.revoke_connector(
        "erp", tenant_id="tenant-1", env="sim",
        actor_id="admin-1", idempotency_key="revoke-1")
    second = await service.revoke_connector(
        "erp", tenant_id="tenant-1", env="sim",
        actor_id="admin-1", idempotency_key="revoke-1")
    assert first.status == second.status == "retired"
    assert [event.action for event in service.audit_events].count(
        "connector.revoked") == 1
    assert service.audit_events[-1].idempotency_key == "revoke-1"


async def test_application_update_version_compatibility_and_retirement(db_session):
    service = ControlPlaneRegistry(db_session)
    await service.register_application(_manifest("mapstore", version="1.0.0"),
                                        agent_version="agent-1")
    updated = await service.register_application(
        _manifest("mapstore", version="1.1.0"), agent_version="agent-1")
    assert updated.version == "1.1.0"
    with pytest.raises(RegistryCompatibilityError, match="older|version"):
        await service.register_application(_manifest("mapstore", version="1.0.0"))
    with pytest.raises(RegistryCompatibilityError, match="compatible"):
        await service.register_application(
            _manifest("other", version="1.0.0"), agent_version="agent-9")
    retired = await service.retire_application(
        "mapstore", tenant_id="tenant-1", env="sim", actor_id="admin-1")
    assert retired.status == "retired"


async def test_capability_discovery_checks_health_scope_and_dependencies(db_session):
    service = ControlPlaneRegistry(db_session)
    await service.register_application(_manifest("mapstore"))
    found = await service.discover_capabilities(
        tenant_id="tenant-1", env="sim", application_id="mapstore",
        operation_scope="orders:read")
    assert [item.name for item in found] == ["orders.read"]
    with pytest.raises(RegistryValidationError, match="dependency"):
        await service.validate_capability_dependencies(
            _manifest("dependent", dependency=True), available_capabilities=())

    await service.register_application(_manifest("sick", health="unhealthy"))
    with pytest.raises(RegistryValidationError, match="health"):
        await service.discover_capabilities(
            tenant_id="tenant-1", env="sim", application_id="sick")


@pytest.mark.parametrize("endpoint", [
    "http://127.0.0.1:8000/v1",
    "https://localhost/v1",
    "https://10.0.0.8/v1",
    "postgresql://db.example/orders",
    "javascript:alert(1)",
    "https://api.example.com/v1?query=DROP%20TABLE%20orders",
])
async def test_data_source_endpoint_policy_rejects_unsafe_targets(db_session, endpoint):
    service = ControlPlaneRegistry(db_session)
    with pytest.raises(RegistryEndpointError):
        await service.register_data_source(_source(endpoint=endpoint))


async def test_data_source_is_read_only_by_default_and_secret_rotation_is_safe(
        db_session):
    service = ControlPlaneRegistry(db_session)
    with pytest.raises(RegistryValidationError, match="read_only"):
        await service.register_data_source(_source(access_mode="read_write"))
    view = await service.register_data_source(_source(), actor_id="ops-1")
    assert view.source_id == "orders"
    assert not hasattr(view, "secret_ref")
    stored = await db_session.scalar(select(DataSource).where(
        DataSource.source_id == "orders"))
    assert stored.secret_ref == "vault://tenant-1/orders"
    rotated = await service.rotate_data_source_secret(
        "orders", tenant_id="tenant-1", env="sim",
        secret_ref="vault://tenant-1/orders-v2", actor_id="ops-1",
        idempotency_key="rotate-secret-1")
    assert rotated.version == "1.0.1"
    assert not hasattr(rotated, "secret_ref")
    assert service.audit_events[-1].secret_ref_present is True
    assert "orders-v2" not in repr(service.audit_events[-1])
    with pytest.raises(RegistryValidationError, match="inline|secret_ref"):
        await service.rotate_data_source_secret(
            "orders", tenant_id="tenant-1", env="sim", secret_ref="sk-raw-token",
            idempotency_key="rotate-invalid")


async def test_data_source_scope_and_allowlist_are_enforced(db_session):
    service = ControlPlaneRegistry(db_session)
    with pytest.raises(RegistryScopeError):
        await service.register_data_source(
            _source(tenant_id="other"), tenant_id="tenant-1", env="sim")
    # The wire contract rejects malformed allowlists before the service is
    # reached; the registry preserves that fail-loud boundary for callers.
    with pytest.raises(ValidationError, match="allowlist"):
        _source(table_allowlist=("",))
