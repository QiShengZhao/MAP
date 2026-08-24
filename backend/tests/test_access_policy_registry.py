"""3J4 AccessPolicy registry authority tests."""
import pytest
from pydantic import ValidationError
from sqlalchemy import select

from agent.control_plane import AccessPolicyContract as ExportedAccessPolicyContract
from agent.control_plane.contracts import (
    AccessPolicyContract, ApplicationManifest, CapabilityContract,
)
from agent.control_plane.registry import (
    ControlPlaneRegistry, RegistryCompatibilityError, RegistryScopeError,
    RegistryValidationError,
)
from app.domain.agent_control_models import AccessPolicy


def test_access_policy_contract_is_exported_from_control_plane_package():
    assert ExportedAccessPolicyContract is AccessPolicyContract


def _manifest(*, tenant_id="tenant-1", env="sim"):
    capability = CapabilityContract(
        application_id="orders", name="orders.read", version="1.0.0",
        tenant_id=tenant_id, env=env, access="read",
        operation_scope=("orders:read",), risk_level="low",
        approval_required=False)
    return ApplicationManifest(
        application_id="orders", name="Orders", version="1.0.0",
        contract_version="1.0.0", tenant_id=tenant_id, env=env,
        capabilities=(capability,))


def _policy(*, version="1.0.0", operation_scope=("orders:read",), **changes):
    values = dict(
        policy_id="orders-policy", application_id="orders", tenant_id="tenant-1",
        env="sim", version=version, effect="allow",
        operation_scope=operation_scope, resource_scope=(
            "connector_id:orders-api", "data_source_id:orders",
            "endpoint:https://api.example.test/orders/*", "operation:orders:read",
        ),
        approval_required=True, approval_role="tenant_admin",
        policy_json={"note": "secret_ref must not be returned", "secret_ref": "vault://hidden"},
    )
    values.update(changes)
    return AccessPolicyContract(**values)


async def _service(db_session):
    service = ControlPlaneRegistry(db_session)
    await service.register_application(_manifest(), actor_id="admin", idempotency_key="app-1")
    return service


def test_access_policy_contract_is_strict_and_approval_role_bound():
    with pytest.raises(ValidationError):
        _policy(unknown_knob=True)
    with pytest.raises(ValidationError):
        _policy(approval_required=True, approval_role=None)
    with pytest.raises(ValidationError):
        _policy(approval_required=False, approval_role="tenant_admin")


async def test_policy_register_list_is_scoped_secret_free_and_idempotent(db_session):
    service = await _service(db_session)
    policy = _policy()
    first = await service.register_access_policy(policy, actor_id="admin", idempotency_key="p-1")
    second = await service.register_access_policy(policy, actor_id="admin", idempotency_key="p-1")
    assert first == second
    assert first.tenant_id == "tenant-1" and first.env == "sim"
    assert not hasattr(first, "policy_json")
    assert len(service.audit_events) == 2  # application + policy registration
    assert all("vault://hidden" not in repr(event) for event in service.audit_events)
    assert tuple(await service.list_access_policies(tenant_id="tenant-1", env="sim")) == (first,)
    assert await service.list_access_policies(tenant_id="other", env="sim") == ()


async def test_policy_idempotency_conflict_precedes_mutation_and_upgrade_keeps_history(db_session):
    service = await _service(db_session)
    await service.register_access_policy(_policy(), actor_id="admin", idempotency_key="p-1")
    with pytest.raises(RegistryValidationError, match="idempotency"):
        await service.register_access_policy(
            _policy(operation_scope=("orders:write",)), actor_id="admin", idempotency_key="p-1")
    row = await db_session.scalar(select(AccessPolicy).where(AccessPolicy.policy_id == "orders-policy"))
    assert row.operation_scope == ["orders:read"]
    upgraded = await service.register_access_policy(
        _policy(version="2.0.0"), actor_id="admin", idempotency_key="p-2")
    assert upgraded.version == "2.0.0"
    assert set(row.lineage["idempotency_fingerprints"]) == {"p-1", "p-2"}


async def test_revoke_is_scoped_idempotent_and_cannot_be_reactivated(db_session):
    service = await _service(db_session)
    await service.register_access_policy(_policy(), actor_id="admin", idempotency_key="p-1")
    revoked = await service.revoke_access_policy(
        "orders-policy", tenant_id="tenant-1", env="sim", actor_id="admin",
        idempotency_key="revoke-1")
    assert revoked.status == "retired"
    assert await service.revoke_access_policy(
        "orders-policy", tenant_id="tenant-1", env="sim", actor_id="admin",
        idempotency_key="revoke-1") == revoked
    with pytest.raises(RegistryValidationError, match="reactivated"):
        await service.register_access_policy(_policy(version="2.0.0"),
                                             actor_id="admin", idempotency_key="p-2")
    with pytest.raises(RegistryScopeError):
        await service.revoke_access_policy("orders-policy", tenant_id="other", env="sim",
                                           actor_id="admin", idempotency_key="r-other")


async def test_policy_scope_must_be_declared_by_active_capability(db_session):
    service = await _service(db_session)
    with pytest.raises(RegistryScopeError, match="not declared"):
        await service.register_access_policy(
            _policy(operation_scope=("orders:write",)), actor_id="admin",
            idempotency_key="p-unknown")
    assert await service.list_access_policies(tenant_id="tenant-1", env="sim") == ()


async def test_policy_id_cannot_rebind_application_on_upgrade(db_session):
    service = await _service(db_session)
    await service.register_access_policy(_policy(), actor_id="admin", idempotency_key="p-1")
    with pytest.raises(RegistryCompatibilityError, match="rebound"):
        await service.register_access_policy(
            _policy(version="2.0.0", application_id="other-app"),
            actor_id="admin", idempotency_key="p-2")
    row = await db_session.scalar(
        select(AccessPolicy).where(AccessPolicy.policy_id == "orders-policy"))
    assert row.application_id == "orders" and row.version == "1.0.0"


async def test_invalid_policy_json_is_rejected_before_database_mutation(db_session):
    service = await _service(db_session)
    payload = _policy().model_dump(mode="json")
    payload["policy_json"] = {"deep": {"Authorization": "Bearer DB-SECRET-XYZ"}}
    with pytest.raises(RegistryValidationError) as error:
        await service.register_access_policy(payload, actor_id="admin", idempotency_key="bad")
    assert "DB-SECRET-XYZ" not in str(error.value)
    assert await service.list_access_policies(tenant_id="tenant-1", env="sim") == ()


async def test_invalid_resource_selector_grammar_is_rejected_before_database_mutation(db_session):
    service = await _service(db_session)
    payload = _policy().model_dump(mode="json")
    payload["resource_scope"] = ["connector_id:orders-api", "orders/*"]
    with pytest.raises(RegistryValidationError, match="invalid access policy"):
        await service.register_access_policy(payload, actor_id="admin", idempotency_key="bad-scope")
    assert await service.list_access_policies(tenant_id="tenant-1", env="sim") == ()


@pytest.mark.parametrize("policy_json", [
    {"nested": {"Authorization": "Bearer SECRET-NESTED"}},
    {"items": [{"password": "SECRET-PASSWORD"}]},
    {"url": "https://user:SECRET-PASS@example.test/path"},
    {"url": "https://example.test/path?access_token=SECRET-QUERY"},
    {"secret_ref": "sk-raw-secret-value"},
    {"secret_ref": "vault://tenant/policy#token=SECRET-FRAGMENT"},
])
def test_policy_json_rejects_inline_credentials_at_any_depth(policy_json):
    with pytest.raises(ValidationError):
        _policy(policy_json=policy_json)


@pytest.mark.parametrize("resource_scope", [
    ("orders/*",),
    ("connector_id:orders-api", "connector_id:other", "data_source_id:orders",
     "endpoint:https://api.example.test/*", "operation:orders:read"),
    ("connector_id:orders-api", "data_source_id:orders",
     "endpoint:https://api.example.test/*"),
    ("connector_id:orders-api", "data_source_id:orders",
     "endpoint:https://api.example.test/*", "operation:orders:read", "unknown:*"),
])
def test_policy_resource_scope_must_use_complete_runtime_vocabulary(resource_scope):
    with pytest.raises(ValidationError):
        _policy(resource_scope=resource_scope)
