"""Durable 3J connector/source/binding audit and fail-closed checks."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from thor.control_plane.contracts import (
    AgentBindingContract,
    ApplicationManifest,
    CapabilityContract,
    ConnectorContract,
    DataSourceContract,
)
from thor.control_plane.registry import (
    ControlPlaneRegistry,
    RegistryValidationError,
)
from thor.domain.agent_control_models import ControlPlaneAuditEvent


def _manifest(*, connector_secret: str | None = "vault://tenant-1/orders"):
    capability = CapabilityContract(
        application_id="orders", name="orders.read", version="1.0.0",
        tenant_id="tenant-1", env="sim", access="read",
        operation_scope=("orders:read",), risk_level="low",
        approval_required=False)
    connector = ConnectorContract(
        connector_id="orders-api", version="1.0.0", tenant_id="tenant-1",
        env="sim", protocol="data_api", endpoint="https://api.example.com/orders",
        secret_ref=connector_secret)
    return ApplicationManifest(
        application_id="orders", name="Orders", version="1.0.0",
        contract_version="1.0.0", tenant_id="tenant-1", env="sim",
        capabilities=(capability,), connector_packs=(connector,))


def _source():
    return DataSourceContract(
        source_id="orders", version="1.0.0", tenant_id="tenant-1", env="sim",
        protocol="data_api", endpoint="https://api.example.com/orders",
        table_allowlist=("orders",), data_classification="confidential",
        secret_ref="vault://tenant-1/orders", access_mode="read_only")


def _binding():
    return AgentBindingContract(
        binding_id="orders-binding", version="1.0.0", tenant_id="tenant-1",
        env="sim", application_id="orders", capability_name="orders.read",
        capability_version="1.0.0", data_source_id="orders",
        operation_scope=("orders:read",),
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1))


@pytest.mark.asyncio
async def test_lifecycle_audit_is_durable_scoped_and_secret_free(db_session, db_engines):
    service = ControlPlaneRegistry(db_session)
    await service.register_application(_manifest(), actor_id="admin",
                                       idempotency_key="app-1")
    await service.register_data_source(_source(), connector_id="orders-api",
                                       actor_id="admin", idempotency_key="source-1")
    await service.register_binding(_binding(), actor_id="admin",
                                   idempotency_key="binding-1")
    await service.revoke_binding("orders-binding", tenant_id="tenant-1", env="sim",
                                 actor_id="admin", idempotency_key="revoke-1")
    await db_session.commit()

    # Read through a fresh session: process-local ``audit_events`` is not the
    # authority and is intentionally empty on this new registry instance.
    from sqlalchemy.ext.asyncio import async_sessionmaker
    from thor_platform.db_bindings import AGENT_CONTROL
    factory = async_sessionmaker(db_engines[AGENT_CONTROL], expire_on_commit=False)
    async with factory() as fresh_session:
        fresh = ControlPlaneRegistry(fresh_session)
        events = await fresh.list_audit_events(tenant_id="tenant-1", env="sim")
        assert fresh.audit_events == []
        assert {event.entity_type for event in events} >= {
            "Application", "DataSource", "AgentBinding"}
        assert all(event.tenant_id == "tenant-1" and event.env == "sim"
                   for event in events)
        assert all("vault://" not in repr(event) for event in events)
        assert await fresh.list_audit_events(tenant_id="other", env="sim") == ()


@pytest.mark.asyncio
async def test_audit_rolls_back_with_mutation_and_replay_is_not_duplicated(db_session):
    service = ControlPlaneRegistry(db_session)
    await service.register_application(_manifest(), idempotency_key="app-1")
    await service.register_application(_manifest(), idempotency_key="app-1")
    await db_session.commit()
    events = await service.list_audit_events(tenant_id="tenant-1", env="sim",
                                              entity_type="Application")
    assert len(events) == 1
    assert events[0].idempotency_key == "app-1"

    await service.register_data_source(_source(), connector_id="orders-api",
                                       idempotency_key="source-1")
    await db_session.rollback()
    async with db_session.begin():
        rows = (await db_session.scalars(select(ControlPlaneAuditEvent).where(
            ControlPlaneAuditEvent.tenant_id == "tenant-1",
            ControlPlaneAuditEvent.env == "sim"))).all()
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_manifest_connector_without_secret_ref_fails_closed_before_persisting(db_session):
    service = ControlPlaneRegistry(db_session)
    with pytest.raises(RegistryValidationError, match="secret_ref"):
        await service.register_application(
            _manifest(connector_secret=None), idempotency_key="missing-secret")
    assert await db_session.scalar(select(ControlPlaneAuditEvent)) is None
