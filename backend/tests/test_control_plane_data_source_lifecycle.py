"""3J2 DataSource rotation/revocation lifecycle contracts.

The registry/API implementations are intentionally exercised through their
public seams here: idempotency is part of the mutation payload, while secret
references are validated as opaque handles and never resolved by the test.
"""
import httpx
import pytest
from datetime import datetime, timedelta, timezone
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from thor.control_plane import api as control_api
from thor.control_plane.contracts import (
    ApplicationManifest,
    CapabilityContract,
    ConnectorContract,
    DataSourceContract,
    AgentBindingContract,
)
from thor.control_plane.registry import (
    ControlPlaneRegistry,
    DataSourceView,
    RegistryIdempotencyConflict,
    RegistryValidationError,
)
from thor.api.deps import AuthContext, get_auth
from thor.domain.agent_control_models import AgentBinding, DataSource
from thor_platform.db_bindings import AGENT_CONTROL


def _manifest() -> ApplicationManifest:
    capability = CapabilityContract(
        application_id="orders", name="orders.read", version="1.0.0",
        tenant_id="tenant-1", env="sim", access="read",
        operation_scope=("orders:read",), risk_level="low",
        approval_required=False)
    connector = ConnectorContract(
        connector_id="orders-api", version="1.0.0", tenant_id="tenant-1",
        env="sim", protocol="data_api", endpoint="https://api.example.com/orders",
        secret_ref="vault://tenant-1/orders")
    return ApplicationManifest(
        application_id="orders", name="Orders", version="1.0.0",
        contract_version="1.0.0", tenant_id="tenant-1", env="sim",
        capabilities=(capability,), connector_packs=(connector,))


def _source(*, version="1.0.0", secret_ref="vault://tenant-1/orders"):
    return DataSourceContract(
        source_id="orders", version=version, tenant_id="tenant-1", env="sim",
        protocol="data_api", endpoint="https://api.example.com/orders",
        table_allowlist=("orders",), data_classification="confidential",
        secret_ref=secret_ref, access_mode="read_only")


def _binding() -> AgentBindingContract:
    return AgentBindingContract(
        binding_id="orders-binding", version="1.0.0", tenant_id="tenant-1",
        env="sim", application_id="orders", capability_name="orders.read",
        capability_version="1.0.0", data_source_id="orders",
        operation_scope=("orders:read",),
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1))


async def _setup(db_session):
    service = ControlPlaneRegistry(db_session)
    await service.register_application(_manifest())
    await service.register_data_source(_source(), connector_id="orders-api",
                                       idempotency_key="source-register")
    return service


@pytest.mark.asyncio
async def test_rotation_is_idempotent_preflighted_and_secret_ref_only(db_session):
    service = await _setup(db_session)
    first = await service.rotate_data_source_secret(
        "orders", tenant_id="tenant-1", env="sim",
        secret_ref="vault://tenant-1/orders-v2", actor_id="ops",
        idempotency_key="rotate-1")
    replay = await service.rotate_data_source_secret(
        "orders", tenant_id="tenant-1", env="sim",
        secret_ref="vault://tenant-1/orders-v2", actor_id="ops",
        idempotency_key="rotate-1")
    assert first == replay and first.version == "1.0.1"
    assert first.status == "active" and not hasattr(first, "secret_ref")
    assert [event.action for event in service.audit_events].count(
        "datasource.secret_rotated") == 1
    with pytest.raises(RegistryIdempotencyConflict, match="idempotency key"):
        await service.rotate_data_source_secret(
            "orders", tenant_id="tenant-1", env="sim",
            secret_ref="vault://tenant-1/orders-v2", actor_id="other",
            idempotency_key="rotate-1")
    with pytest.raises(RegistryValidationError, match="idempotency key"):
        await service.rotate_data_source_secret(
            "orders", tenant_id="tenant-1", env="sim",
            secret_ref="vault://tenant-1/orders-v3", idempotency_key="rotate-1")
    unchanged = (await service.list_data_sources(
        tenant_id="tenant-1", env="sim"))[0]
    assert unchanged.version == "1.0.1"
    with pytest.raises(RegistryValidationError, match="idempotency_key"):
        await service.rotate_data_source_secret(
            "orders", tenant_id="tenant-1", env="sim",
            secret_ref="vault://tenant-1/orders-v3")


@pytest.mark.asyncio
async def test_revoke_is_immediate_idempotent_and_cannot_be_reactivated(db_session):
    service = await _setup(db_session)
    revoked = await service.revoke_data_source(
        "orders", tenant_id="tenant-1", env="sim", actor_id="ops",
        idempotency_key="revoke-1")
    replay = await service.revoke_data_source(
        "orders", tenant_id="tenant-1", env="sim", actor_id="ops",
        idempotency_key="revoke-1")
    assert revoked == replay and revoked.status == "retired"
    assert [event.action for event in service.audit_events].count(
        "datasource.revoked") == 1
    with pytest.raises(RegistryIdempotencyConflict, match="idempotency key"):
        await service.revoke_data_source(
            "orders", tenant_id="tenant-1", env="sim", actor_id="other",
            idempotency_key="revoke-1")
    # A new key cannot create a second revoke fact or resurrect the row.
    again = await service.revoke_data_source(
        "orders", tenant_id="tenant-1", env="sim", idempotency_key="revoke-2")
    assert again.status == "retired"
    assert [event.action for event in service.audit_events].count(
        "datasource.revoked") == 1
    with pytest.raises(RegistryValidationError, match="reactivat"):
        await service.register_data_source(
            _source(version="2.0.0"), connector_id="orders-api",
            idempotency_key="restore")
    with pytest.raises(RegistryValidationError, match="reactivat"):
        await service.rotate_data_source_secret(
            "orders", tenant_id="tenant-1", env="sim",
            secret_ref="vault://tenant-1/orders-v3", idempotency_key="rotate-after")
    assert await db_session.scalar(select(func.count(DataSource.id))) == 1


@pytest.mark.asyncio
async def test_rotation_idempotency_is_durable_across_registry_sessions_and_preflighted(db_session, db_engines):
    service = await _setup(db_session)
    first = await service.rotate_data_source_secret(
        "orders", tenant_id="tenant-1", env="sim",
        secret_ref="vault://tenant-1/orders-v2", actor_id="ops",
        idempotency_key="rotate-durable")
    await db_session.commit()
    factory = async_sessionmaker(db_engines[AGENT_CONTROL], expire_on_commit=False)
    async with factory() as fresh_session:
        fresh = ControlPlaneRegistry(fresh_session)
        replay = await fresh.rotate_data_source_secret(
            "orders", tenant_id="tenant-1", env="sim",
            secret_ref="vault://tenant-1/orders-v2", actor_id="ops",
            idempotency_key="rotate-durable")
        assert replay == first and fresh.audit_events == []
        with pytest.raises(RegistryIdempotencyConflict):
            await fresh.rotate_data_source_secret(
                "orders", tenant_id="tenant-1", env="sim",
                secret_ref="vault://tenant-1/orders-v3", actor_id="ops",
                idempotency_key="rotate-durable")
        row = await fresh_session.scalar(select(DataSource).where(
            DataSource.source_id == "orders"))
        assert row.version == "1.0.1" and row.secret_ref.endswith("orders-v2")


@pytest.mark.asyncio
async def test_rotation_requires_semver_and_source_revoke_cascades_active_binding(db_session):
    service = await _setup(db_session)
    binding = await service.register_binding(_binding(), idempotency_key="bind-1")
    row = await db_session.scalar(select(DataSource).where(DataSource.source_id == "orders"))
    row.version = "legacy-release"
    await db_session.flush()
    with pytest.raises(RegistryValidationError, match="semantic version"):
        await service.rotate_data_source_secret(
            "orders", tenant_id="tenant-1", env="sim",
            secret_ref="vault://tenant-1/orders-v2", actor_id="ops",
            idempotency_key="rotate-semver")
    assert row.version == "legacy-release"
    row.version = "1.0.0"
    await db_session.flush()
    await service.revoke_data_source(
        "orders", tenant_id="tenant-1", env="sim", actor_id="ops",
        idempotency_key="revoke-with-binding")
    stored = await db_session.scalar(select(AgentBinding).where(
        AgentBinding.binding_id == binding.binding_id))
    assert stored is not None and stored.revoked is True and stored.status == "revoked"
    assert any(event.action == "binding.revoked" and event.details["reason"] == "data_source_revoked"
               for event in service.audit_events)


@pytest.mark.asyncio
async def test_connector_revoke_retires_its_source_and_active_binding_only_in_scope(db_session):
    service = await _setup(db_session)
    binding = await service.register_binding(_binding(), idempotency_key="bind-connector")

    await service.revoke_connector(
        "orders-api", tenant_id="tenant-1", env="sim", actor_id="ops",
        idempotency_key="connector-revoke")

    source = await db_session.scalar(select(DataSource).where(
        DataSource.source_id == "orders", DataSource.tenant_id == "tenant-1",
        DataSource.env == "sim"))
    stored_binding = await db_session.scalar(select(AgentBinding).where(
        AgentBinding.binding_id == binding.binding_id,
        AgentBinding.tenant_id == "tenant-1", AgentBinding.env == "sim"))
    assert source is not None and source.status == "retired"
    assert stored_binding is not None and stored_binding.status == "revoked"
    assert stored_binding.revoked is True
    assert any(event.action == "datasource.retired" and
               event.details["reason"] == "connector_revoked"
               for event in service.audit_events)
    assert any(event.action == "binding.revoked" and
               event.details["reason"] == "connector_revoked"
               for event in service.audit_events)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "secret_ref",
    (
        "https://user:password@example.test/secret",
        "vault://tenant-1/orders?token=raw-token",
        "vault://tenant-1/orders?api_key=raw-key",
        "vault://tenant-1/orders#token:raw-token",
        "Bearer raw-token",
    ),
)
async def test_rotation_rejects_secret_ref_before_db_or_audit_mutation(
        db_session, secret_ref):
    service = await _setup(db_session)
    before = await db_session.scalar(select(DataSource).where(
        DataSource.source_id == "orders"))
    before_version = before.version
    before_secret_ref = before.secret_ref
    before_audits = tuple(service.audit_events)

    with pytest.raises(RegistryValidationError, match="secret_ref|credential|userinfo"):
        await service.rotate_data_source_secret(
            "orders", tenant_id="tenant-1", env="sim", secret_ref=secret_ref,
            idempotency_key=f"rotate-invalid-{secret_ref[:8]}")

    after = await db_session.scalar(select(DataSource).where(
        DataSource.source_id == "orders"))
    assert after.version == before_version
    assert after.secret_ref == before_secret_ref
    assert tuple(service.audit_events) == before_audits


@pytest.mark.asyncio
async def test_lifecycle_api_delegates_scoped_idempotent_mutations():
    calls = []

    class Registry:
        async def rotate_data_source_secret(self, source_id, **kwargs):
            calls.append(("rotate", source_id, kwargs))
            return DataSourceView(
                id="s1", source_id=source_id, version="1.0.1",
                tenant_id=kwargs["tenant_id"], env=kwargs["env"], protocol="data_api",
                endpoint="https://api.example.com/orders", schema_allowlist=(),
                table_allowlist=("orders",), field_allowlist=(),
                data_classification="confidential", access_mode="read_only",
                status="active")

        async def revoke_data_source(self, source_id, **kwargs):
            calls.append(("revoke", source_id, kwargs))
            return {"source_id": source_id, "status": "retired",
                    "tenant_id": kwargs["tenant_id"], "env": kwargs["env"]}

    app = FastAPI()
    app.include_router(control_api.router)
    app.dependency_overrides[get_auth] = lambda: AuthContext(
        user_id="admin", tenant_id="tenant-1", role="admin")
    app.dependency_overrides[control_api.get_control_registry] = lambda: Registry()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as client:
        scope = {"tenant_id": "tenant-1", "env": "sim"}
        rotated = await client.post("/v1/agent-control/data-sources/rotate-secret",
                                    json={**scope, "source_id": "orders",
                                          "secret_ref": "vault://tenant-1/orders-v2",
                                          "idempotency_key": "rotate-api"})
        revoked = await client.post("/v1/agent-control/data-sources/orders/revoke",
                                    json={**scope, "idempotency_key": "revoke-api"})
    assert rotated.status_code == 200 and revoked.status_code == 200
    assert calls[0][2]["idempotency_key"] == "rotate-api"
    assert calls[1][2]["idempotency_key"] == "revoke-api"
    assert "vault://tenant-1/orders-v2" not in rotated.text


@pytest.mark.asyncio
async def test_lifecycle_api_maps_durable_idempotency_conflict_to_secret_free_409():
    class Registry:
        async def rotate_data_source_secret(self, _source_id, **_kwargs):
            raise RegistryIdempotencyConflict("secret_ref=vault://must-not-leak")

    app = FastAPI()
    app.include_router(control_api.router)
    app.dependency_overrides[get_auth] = lambda: AuthContext(
        user_id="admin", tenant_id="tenant-1", role="admin")
    app.dependency_overrides[control_api.get_control_registry] = lambda: Registry()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as client:
        response = await client.post("/v1/agent-control/data-sources/rotate-secret",
                                     json={"tenant_id": "tenant-1", "env": "sim",
                                           "source_id": "orders",
                                           "secret_ref": "vault://tenant-1/orders-v2",
                                           "idempotency_key": "rotation-conflict"})
    assert response.status_code == 409
    assert "must-not-leak" not in response.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("payload", "sensitive_value"),
    (
        ({"tenant_id": "tenant-1", "env": "sim", "source_id": "orders",
          "secret_ref": "vault://tenant-1/orders", "idempotency_key": "rotate-safe",
          "password": "rotation-password-do-not-echo"},
         "rotation-password-do-not-echo"),
        ({"tenant_id": "tenant-1", "env": "sim", "source_id": "orders",
          "secret_ref": "vault://tenant-1/orders", "idempotency_key": "rotate-safe",
          "token": "rotation-token-do-not-echo"},
         "rotation-token-do-not-echo"),
        ({"tenant_id": "tenant-1", "env": "sim", "source_id": "orders",
          "secret_ref": "vault://tenant-1/orders", "idempotency_key": "rotate-safe",
          "unexpected": "extra-raw-value-do-not-echo"},
         "extra-raw-value-do-not-echo"),
        ({"tenant_id": "tenant-1", "env": "sim", "source_id": "orders",
          "secret_ref": "Bearer inline-secret-do-not-echo", "idempotency_key": "rotate-safe"},
         "inline-secret-do-not-echo"),
        ({"tenant_id": "tenant-1", "env": "sim", "source_id": "orders",
          "secret_ref": "", "idempotency_key": "rotate-safe"}, ""),
        ({"tenant_id": "tenant-1", "env": "sim", "source_id": "orders",
          "secret_ref": "vault://" + "x" * 300, "idempotency_key": "rotate-safe"},
         "x" * 300),
        ({"tenant_id": "tenant-1", "env": "sim", "source_id": "orders",
          "secret_ref": "vault://tenant-1/orders", "idempotency_key": "k" * 256},
         "k" * 256),
    ),
)
async def test_rotation_parse_failures_are_stable_secret_free_422(payload, sensitive_value):
    app = FastAPI()
    app.include_router(control_api.router)
    app.dependency_overrides[get_auth] = lambda: AuthContext(
        user_id="admin", tenant_id="tenant-1", role="admin")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as client:
        response = await client.post("/v1/agent-control/data-sources/rotate-secret",
                                     json=payload)
    assert response.status_code == 422
    assert response.json() == {"detail": "control-plane rotation request is invalid"}
    if sensitive_value:
        assert sensitive_value not in response.text


@pytest.mark.asyncio
async def test_rotation_malformed_json_is_stable_secret_free_422():
    app = FastAPI()
    app.include_router(control_api.router)
    app.dependency_overrides[get_auth] = lambda: AuthContext(
        user_id="admin", tenant_id="tenant-1", role="admin")
    raw_secret = "malformed-rotation-secret-do-not-echo"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as client:
        response = await client.post(
            "/v1/agent-control/data-sources/rotate-secret",
            content='{"secret_ref":"' + raw_secret,
            headers={"content-type": "application/json"})
    assert response.status_code == 422
    assert response.json() == {"detail": "control-plane rotation request is invalid"}
    assert raw_secret not in response.text
