"""3J registry connector/binding persistence tests."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from agent.control_plane.contracts import (
    AgentBindingContract,
    ApplicationManifest,
    CapabilityContract,
    ConnectorContract,
    DataSourceContract,
)
from agent.control_plane.registry import (
    ControlPlaneRegistry,
    RegistryCompatibilityError,
    RegistryScopeError,
    RegistryValidationError,
)
from app.domain.agent_control_models import AgentBinding, Connector, DataSource


def _cap(application_id="orders", name="orders.read", *, access="read",
         version="1.0.0", tenant_id="tenant-1", env="sim"):
    scope = "orders:read" if access == "read" else "orders:write"
    return CapabilityContract(
        application_id=application_id, name=name, version=version,
        tenant_id=tenant_id, env=env, access=access,
        operation_scope=(scope,), risk_level="high" if access == "write" else "low",
        approval_required=access == "write", approval_role="tenant_admin" if access == "write" else None,
        idempotency_key="{tenant_id}:{request_id}" if access == "write" else None)


def _connector(*, connector_id="orders-api", version="1.0.0",
               tenant_id="tenant-1", env="sim", endpoint="https://api.example.com/orders",
               protocol="data_api", secret_ref="vault://tenant-1/orders"):
    return ConnectorContract(
        connector_id=connector_id, version=version, tenant_id=tenant_id, env=env,
        protocol=protocol, endpoint=endpoint, secret_ref=secret_ref)


def _source(*, source_id="orders", connector_id=None, access_mode="read_only",
            version="1.0.0", tenant_id="tenant-1", env="sim", protocol="data_api"):
    return DataSourceContract(
        source_id=source_id, version=version, tenant_id=tenant_id, env=env,
        protocol=protocol, endpoint="https://api.example.com/orders",
        table_allowlist=("orders",), field_allowlist=("orders.id",),
        data_classification="confidential", secret_ref="vault://tenant-1/orders",
        access_mode=access_mode)


def _manifest(*, include_write=False):
    caps = [_cap()]
    if include_write:
        caps.append(_cap(name="orders.write", access="write"))
    return ApplicationManifest(
        application_id="orders", name="Orders", version="1.0.0",
        contract_version="1.0.0", tenant_id="tenant-1", env="sim",
        capabilities=tuple(caps),
        connector_packs=(_connector(),))


def _binding(*, name="orders.read", access="read", source_id="orders",
             version="1.0.0", expires_at=None, approval_ref=None):
    return AgentBindingContract(
        binding_id=f"binding-{name}", version=version, tenant_id="tenant-1", env="sim",
        application_id="orders", capability_name=name, capability_version="1.0.0",
        data_source_id=source_id,
        operation_scope=("orders:read",) if access == "read" else ("orders:write",),
        expires_at=expires_at or (datetime.now(timezone.utc) + timedelta(hours=1)),
        approval_ref=approval_ref)


async def _setup(db_session, *, include_write=False):
    service = ControlPlaneRegistry(db_session)
    await service.register_application(_manifest(include_write=include_write))
    await service.register_data_source(_source(connector_id="orders-api"), connector_id="orders-api")
    return service


async def test_connector_register_get_list_idempotency_and_downgrade(db_session):
    service = ControlPlaneRegistry(db_session)
    connector = _connector()
    first = await service.register_connector(connector, idempotency_key="connector-1")
    replay = await service.register_connector(connector, idempotency_key="connector-1")
    assert first.id == replay.id
    assert await db_session.scalar(select(func.count(Connector.id))) == 1
    assert len(service.audit_events) == 1
    assert await service.get_connector("orders-api", tenant_id="tenant-1", env="sim") == first
    assert [item.connector_id for item in await service.list_connectors(
        tenant_id="tenant-1", env="sim")] == ["orders-api"]
    # Reusing a key with a changed payload is rejected before any row mutation.
    with pytest.raises(RegistryValidationError, match="idempotency key"):
        await service.register_connector(
            _connector(endpoint="https://api.example.com/other"),
            idempotency_key="connector-1")
    # A different key reaches the version/fingerprint conflict check.
    with pytest.raises(RegistryValidationError, match="same connector version"):
        await service.register_connector(
            _connector(endpoint="https://api.example.com/other"),
            idempotency_key="connector-2")
    with pytest.raises(RegistryCompatibilityError):
        await service.register_connector(_connector(version="0.9.0"))

    # An old key cannot be used to smuggle an upgrade: the preflight check
    # happens before the existing row is mutated.
    with pytest.raises(RegistryValidationError, match="idempotency key"):
        await service.register_connector(
            _connector(version="2.0.0", endpoint="https://api.example.com/v2"),
            idempotency_key="connector-1")
    unchanged = await service.get_connector("orders-api", tenant_id="tenant-1", env="sim")
    assert unchanged.version == "1.0.0"
    assert unchanged.endpoint == "https://api.example.com/orders"


async def test_connector_scope_endpoint_and_secret_are_fail_closed(db_session):
    service = ControlPlaneRegistry(db_session)
    with pytest.raises(RegistryValidationError, match="secret_ref"):
        await service.register_connector(_connector(secret_ref=None))
    with pytest.raises(RegistryScopeError, match="does not match"):
        await service.register_connector(
            _connector(tenant_id="tenant-1", env="prod"), tenant_id="tenant-2", env="sim")
    with pytest.raises(Exception):
        await service.register_connector(_connector(endpoint="https://127.0.0.1/orders"))


async def test_data_source_rejects_connector_protocol_mismatch_without_persisting(
        db_session):
    service = ControlPlaneRegistry(db_session)
    await service.register_connector(_connector(
        connector_id="orders-http", protocol="http_api",
        endpoint="https://api.example.com/orders/http",
        secret_ref="vault://tenant-1/orders-http"))
    with pytest.raises(RegistryValidationError, match="protocol mismatch"):
        await service.register_data_source(
            _source(source_id="mismatched", protocol="data_api"),
            connector_id="orders-http")
    assert await db_session.scalar(select(func.count(DataSource.id))) == 0


async def test_binding_requires_active_exact_dependencies_and_scope(db_session):
    service = await _setup(db_session)
    view = await service.register_binding(_binding(), idempotency_key="binding-1")
    assert view.status == "active" and view.approval_ref_present is False
    assert view.expires_at.tzinfo is not None
    assert await service.get_binding(view.binding_id, tenant_id="tenant-1", env="sim") == view
    assert len(await service.list_bindings(tenant_id="tenant-1", env="sim")) == 1
    with pytest.raises(RegistryValidationError, match="dependency"):
        await service.register_binding(_binding(source_id="missing"))
    with pytest.raises(RegistryValidationError, match="not registered"):
        await service.get_binding(view.binding_id, tenant_id="tenant-2", env="sim")


async def test_binding_write_requires_read_write_source_and_approval(db_session):
    service = await _setup(db_session, include_write=True)
    with pytest.raises(RegistryValidationError, match="access mode"):
        await service.register_binding(_binding(name="orders.write", access="write"))
    await service.register_connector(_connector(
        connector_id="orders-write-api", protocol="http_api",
        endpoint="https://api.example.com/orders/write",
        secret_ref="vault://tenant-1/orders-write"))
    await service.register_data_source(
        _source(source_id="orders-write", connector_id="orders-api",
                access_mode="read_write", protocol="http_api"),
        connector_id="orders-write-api", allow_write=True)
    with pytest.raises(RegistryValidationError, match="approval_ref"):
        await service.register_binding(_binding(name="orders.write", access="write",
                                                source_id="orders-write"))
    binding = _binding(name="orders.write", access="write", source_id="orders-write",
                       approval_ref="approval-1")
    view = await service.register_binding(binding)
    assert view.approval_ref_present is True


async def test_binding_expiry_revoke_is_immediate_and_revoke_idempotent(db_session):
    service = await _setup(db_session)
    binding = _binding()
    view = await service.register_binding(binding)
    revoked = await service.revoke_binding(view.binding_id, tenant_id="tenant-1", env="sim")
    again = await service.revoke_binding(view.binding_id, tenant_id="tenant-1", env="sim")
    assert revoked.revoked and revoked.status == "revoked"
    assert again == revoked
    assert [event.action for event in service.audit_events].count("binding.revoked") == 1
    assert all("vault://" not in repr(event) for event in service.audit_events)


async def test_binding_same_version_conflict_and_idempotency_payload_conflict(db_session):
    service = await _setup(db_session)
    binding = _binding()
    await service.register_binding(binding, idempotency_key="same")
    with pytest.raises(RegistryValidationError, match="idempotency key"):
        await service.register_binding(
            _binding(expires_at=datetime.now(timezone.utc) + timedelta(days=2)),
            idempotency_key="same")
    with pytest.raises(RegistryValidationError, match="same binding version"):
        await service.register_binding(
            _binding(expires_at=datetime.now(timezone.utc) + timedelta(days=2)),
            idempotency_key="different")
    with pytest.raises(RegistryValidationError, match="idempotency key"):
        await service.register_binding(
            _binding(version="2.0.0",
                     expires_at=datetime.now(timezone.utc) + timedelta(days=2)),
            idempotency_key="same")
    unchanged = await service.get_binding(
        "binding-orders.read", tenant_id="tenant-1", env="sim")
    assert unchanged.version == "1.0.0"


async def test_revoked_binding_cannot_be_reactivated_by_higher_version(db_session):
    service = await _setup(db_session)
    binding = _binding()
    view = await service.register_binding(binding)
    await service.revoke_binding(view.binding_id, tenant_id="tenant-1", env="sim")
    with pytest.raises(RegistryValidationError, match="reactivated"):
        await service.register_binding(
            _binding(version="2.0.0"), idempotency_key="restore-attempt")


async def test_connector_revoke_is_scoped_idempotent_and_blocks_new_binding(db_session):
    service = await _setup(db_session)
    revoked = await service.revoke_connector(
        "orders-api", tenant_id="tenant-1", env="sim", actor_id="ops-1")
    again = await service.revoke_connector(
        "orders-api", tenant_id="tenant-1", env="sim", actor_id="ops-2")
    assert revoked.status == "retired" and again == revoked
    assert [event.action for event in service.audit_events].count(
        "connector.revoked") == 1
    with pytest.raises(RegistryValidationError, match="dependency is not active"):
        await service.register_binding(_binding(), idempotency_key="after-revoke")
    with pytest.raises(RegistryValidationError, match="not registered"):
        await service.revoke_connector(
            "orders-api", tenant_id="tenant-2", env="sim")


async def test_data_api_read_write_is_rejected_and_write_binding_cannot_use_it(db_session):
    service = await _setup(db_session, include_write=True)
    with pytest.raises(RegistryValidationError, match="data_api"):
        await service.register_data_source(
            _source(source_id="orders-write", access_mode="read_write"),
            connector_id="orders-api", allow_write=True)
