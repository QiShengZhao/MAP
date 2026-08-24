"""3J4 persistent AccessPolicy receipt and ConnectorRuntime integration tests."""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from agent.control_plane import (
    AccessPolicyReceipt,
    AccessPolicyRuntimeChecker,
    ApprovalReceipt,
    ApprovalVerificationRequest,
    make_registry_access_policy_loader,
)
from agent.control_plane.contracts import (
    AccessPolicyContract,
    AgentBindingContract,
    ApplicationManifest,
    CapabilityContract,
    ConnectorContract,
)
from agent.control_plane.registry import AccessPolicyView, ControlPlaneRegistry
from agent.control_plane.runtime import (
    AuthorizationRuntimeError,
    BindingContext,
    ConnectorRuntime,
    ReplayError,
    RuntimeAuthorizationRequest,
)


TENANT = "tenant-1"
APP = "mapstore"
ENDPOINT = "https://api.example.test/v1"


def _capability(**overrides):
    value = {
        "application_id": APP, "name": "catalog.read", "version": "1.0.0",
        "tenant_id": TENANT, "env": "sim", "access": "read",
        "operation_scope": ("catalog:read",), "risk_level": "low",
        "approval_required": False,
    }
    value.update(overrides)
    return CapabilityContract(**value)


def _connector(**overrides):
    value = {
        "connector_id": "catalog-api", "version": "1.0.0",
        "tenant_id": TENANT, "env": "sim", "protocol": "data_api",
        "endpoint": ENDPOINT, "secret_ref": "vault://tenant-1/catalog",
    }
    value.update(overrides)
    return ConnectorContract(**value)


def _binding(**overrides):
    value = {
        "binding_id": "binding-1", "version": "1.0.0",
        "tenant_id": TENANT, "env": "sim", "application_id": APP,
        "capability_name": "catalog.read", "capability_version": "1.0.0",
        "data_source_id": "catalog", "operation_scope": ("catalog:read",),
        "expires_at": datetime.now(timezone.utc) + timedelta(hours=1),
    }
    value.update(overrides)
    return AgentBindingContract(**value)


def _context(*, capability=None, binding=None, connector=None):
    capability = capability or _capability()
    binding = binding or _binding()
    connector = connector or _connector()
    return BindingContext(
        capability=capability, binding=binding, connector=connector,
        application_version="1.0.0", resolved_data_source_id="catalog",
        resolved_connector_id="catalog-api",
    )


def _view(*, policy_id="policy-1", effect="allow", status="active",
          tenant_id=TENANT, env="sim", application_id=APP,
          operation_scope=("catalog:read",), resource_scope=None,
          approval_required=False, approval_role=""):
    return AccessPolicyView(
        id=f"row-{policy_id}", policy_id=policy_id,
        application_id=application_id, tenant_id=tenant_id, env=env,
        version="1.0.0", effect=effect,
        operation_scope=operation_scope,
        resource_scope=resource_scope or (
            "connector_id:catalog-api", "data_source_id:catalog",
            "endpoint:https://api.example.test/*", "operation:catalog:read",
        ), approval_required=approval_required, approval_role=approval_role,
        status=status,
    )


def _approval_receipt(request, **overrides):
    value = {
        "approval_ref": request.approval_ref, "role": request.role,
        "granted": True, "approver_id": "admin-1",
        "approved_at": datetime.now(timezone.utc),
        "verified_at": datetime.now(timezone.utc),
        "tenant_id": request.tenant_id, "env": request.env,
        "application_id": request.application_id,
        "application_version": request.application_version,
        "policy_id": request.policy_id, "policy_version": request.policy_version,
        "operation": request.operation, "operation_scope": request.operation_scope,
        "resource_scope": request.resource_scope,
        "connector_id": request.connector_id,
        "data_source_id": request.data_source_id, "endpoint": request.endpoint,
    }
    value.update(overrides)
    return ApprovalReceipt(**value)


class _Transport:
    def __init__(self, *, fail=False):
        self.calls = []
        self.fail = fail

    def request(self, **kwargs):
        self.calls.append(kwargs)
        if self.fail:
            raise ConnectionError("third-party secret should not escape")
        return {"ok": True}

    def connection_test(self, **kwargs):
        self.calls.append(kwargs)
        return {"healthy": True}


async def _secret(_ref):
    return "resolved-secret"


@pytest.mark.asyncio
async def test_real_runtime_invoke_and_connection_test_use_persistent_loader_and_revoke_next_call():
    current = [_view(resource_scope=(
        "connector_id:catalog-api", "data_source_id:catalog",
        "endpoint:https://api.example.test/*", "operation:*",
    ))]
    loader_calls = []

    async def policy_loader(tenant_id, env, application_id):
        loader_calls.append((tenant_id, env, application_id))
        return tuple(current)

    checker = AccessPolicyRuntimeChecker(policy_loader=policy_loader)
    transport = _Transport()
    runtime = ConnectorRuntime(
        transport=transport, secret_resolver=_secret, policy_checker=checker,
    )
    kwargs = dict(
        binding=_context(), tenant_id=TENANT, env="sim", operation="catalog:read",
        operation_scope=("catalog:read",), payload={}, application_version="1.0.0",
        capability=_capability(), connector=_connector(),
    )
    result = await runtime.invoke(**kwargs)
    assert result.payload == {"ok": True}
    tested = await runtime.connection_test(
        binding=_context(), tenant_id=TENANT, env="sim",
        operation_scope=("catalog:read",), application_version="1.0.0",
        capability=_capability(), connector=_connector(),
    )
    assert tested.operation == "__connection_test__"
    assert len(loader_calls) == 2

    current[:] = [_view(status="retired")]
    with pytest.raises(AuthorizationRuntimeError) as denied:
        await runtime.invoke(**kwargs)
    assert str(denied.value) == "binding policy denied operation"
    assert len(transport.calls) == 2


@pytest.mark.asyncio
async def test_sqlite_registry_loader_wires_registered_policy_and_observes_revoke(db_session):
    """The runtime consumes the Registry public view, never a hand-built DTO."""
    registry = ControlPlaneRegistry(db_session)
    manifest = ApplicationManifest(
        application_id=APP, name="MAPstore", version="1.0.0",
        contract_version="1.0.0", tenant_id=TENANT, env="sim",
        capabilities=(_capability(),),
    )
    await registry.register_application(
        manifest, actor_id="admin", idempotency_key="app-1")
    registered = await registry.register_access_policy(
        AccessPolicyContract(
            policy_id="catalog-policy", application_id=APP, tenant_id=TENANT,
            env="sim", version="1.0.0", effect="allow",
            operation_scope=("catalog:read",), resource_scope=(
                "connector_id:catalog-api", "data_source_id:catalog",
                "endpoint:https://api.example.test/*", "operation:catalog:read",
            ),
        ), actor_id="admin", idempotency_key="policy-1")
    loader = make_registry_access_policy_loader(registry)
    assert await loader(TENANT, "sim", APP) == (registered,)
    transport = _Transport()
    runtime = ConnectorRuntime(
        transport=transport, secret_resolver=_secret,
        policy_checker=AccessPolicyRuntimeChecker(policy_loader=loader),
    )
    kwargs = dict(
        binding=_context(), tenant_id=TENANT, env="sim", operation="catalog:read",
        operation_scope=("catalog:read",), payload={}, application_version="1.0.0",
        capability=_capability(), connector=_connector(),
    )
    assert (await runtime.invoke(**kwargs)).payload == {"ok": True}
    await registry.revoke_access_policy(
        "catalog-policy", tenant_id=TENANT, env="sim", actor_id="admin",
        idempotency_key="revoke-1")
    with pytest.raises(AuthorizationRuntimeError, match="binding policy denied"):
        await runtime.invoke(**kwargs)
    assert len(transport.calls) == 1


@pytest.mark.asyncio
async def test_runtime_loader_readbacks_committed_revoke_from_another_registry_session(
        db_engines):
    """The injected runtime must not retain an ORM identity-map policy cache."""
    from app.infra.db_bindings import AGENT_CONTROL

    factory = async_sessionmaker(db_engines[AGENT_CONTROL], expire_on_commit=False)
    policy = AccessPolicyContract(
        policy_id="catalog-policy", application_id=APP, tenant_id=TENANT,
        env="sim", version="1.0.0", effect="allow",
        operation_scope=("catalog:read",), resource_scope=(
            "connector_id:catalog-api", "data_source_id:catalog",
            "endpoint:https://api.example.test/*", "operation:catalog:read",
        ),
    )
    async with factory() as writer:
        registry = ControlPlaneRegistry(writer)
        await registry.register_application(
            ApplicationManifest(
                application_id=APP, name="MAPstore", version="1.0.0",
                contract_version="1.0.0", tenant_id=TENANT, env="sim",
                capabilities=(_capability(),),
            ), actor_id="admin", idempotency_key="app-1")
        await registry.register_access_policy(
            policy, actor_id="admin", idempotency_key="policy-1")
        await writer.commit()

    async with factory() as reader:
        loader = make_registry_access_policy_loader(ControlPlaneRegistry(reader))
        transport = _Transport()
        runtime = ConnectorRuntime(
            transport=transport, secret_resolver=_secret,
            policy_checker=AccessPolicyRuntimeChecker(policy_loader=loader),
        )
        kwargs = dict(
            binding=_context(), tenant_id=TENANT, env="sim",
            operation="catalog:read", operation_scope=("catalog:read",),
            payload={}, application_version="1.0.0", capability=_capability(),
            connector=_connector(),
        )
        assert (await runtime.invoke(**kwargs)).payload == {"ok": True}
        # Keep the reader's identity map but release its SQLite read
        # transaction before another authority session commits the revoke.
        await reader.commit()

        async with factory() as revoker:
            registry = ControlPlaneRegistry(revoker)
            await registry.revoke_access_policy(
                "catalog-policy", tenant_id=TENANT, env="sim", actor_id="admin",
                idempotency_key="revoke-1")
            await revoker.commit()

        with pytest.raises(AuthorizationRuntimeError, match="binding policy denied"):
            await runtime.invoke(**kwargs)
        assert len(transport.calls) == 1


@pytest.mark.asyncio
async def test_registry_loader_filters_application_and_rejects_non_public_output():
    class Registry:
        def __init__(self):
            self.calls = []

        async def list_access_policies(self, *, tenant_id, env):
            self.calls.append((tenant_id, env))
            return (_view(policy_id="other", application_id="other-app"), _view())

    registry = Registry()
    loader = make_registry_access_policy_loader(registry)
    assert await loader(TENANT, "sim", APP) == (_view(),)
    assert registry.calls == [(TENANT, "sim")]

    class InvalidOutputRegistry:
        async def list_access_policies(self, *, tenant_id, env):
            return [_view()]

    with pytest.raises(ValueError, match="invalid policy collection"):
        await make_registry_access_policy_loader(InvalidOutputRegistry())(TENANT, "sim", APP)


@pytest.mark.asyncio
async def test_deny_precedence_cross_scope_and_resource_mismatch_fail_closed():
    policies = [_view(policy_id="allow"), _view(policy_id="deny", effect="deny")]

    async def policy_loader(tenant_id, env, application_id):
        return tuple(policies)

    checker = AccessPolicyRuntimeChecker(policy_loader=policy_loader)
    request_context = _context()
    from agent.control_plane.runtime import RuntimeAuthorizationRequest
    request = RuntimeAuthorizationRequest(
        context=request_context, tenant_id=TENANT, env="sim",
        application_version="1.0.0", operation="catalog:read",
        operation_scope=("catalog:read",), payload={}, approval_ref=None,
        idempotency_key=None,
    )
    assert await checker(request) is False
    policies[:] = [_view(policy_id="allow")]
    assert await checker(request) is True
    policies[:] = [_view(policy_id="foreign", tenant_id="other")]
    assert await checker(request) is False
    policies[:] = [_view(policy_id="foreign-env", env="prod")]
    assert await checker(request) is False
    policies[:] = [_view(policy_id="foreign-app", application_id="other-app")]
    assert await checker(request) is False
    policies[:] = [_view(policy_id="bad-resource", resource_scope=(
        "connector_id:other-api", "data_source_id:catalog",
        "endpoint:https://api.example.test/*", "operation:catalog:read",
    ))]
    assert await checker(request) is False


@pytest.mark.asyncio
async def test_retired_policy_blocks_only_its_matching_resource_scope():
    active_catalog = _view(policy_id="catalog-allow")
    retired_orders = _view(
        policy_id="orders-retired", status="retired", operation_scope=("orders:read",),
        resource_scope=(
            "connector_id:orders-api", "data_source_id:orders",
            "endpoint:https://orders.example.test/*", "operation:orders:read",
        ),
    )
    policies = [active_catalog, retired_orders]

    async def policy_loader(tenant_id, env, application_id):
        return tuple(policies)

    request = RuntimeAuthorizationRequest(
        context=_context(), tenant_id=TENANT, env="sim",
        application_version="1.0.0", operation="catalog:read",
        operation_scope=("catalog:read",), payload={}, approval_ref=None,
        idempotency_key=None,
    )
    checker = AccessPolicyRuntimeChecker(policy_loader=policy_loader)
    assert await checker(request) is True
    policies[:] = [active_catalog, _view(policy_id="catalog-retired", status="retired")]
    assert await checker(request) is False


@pytest.mark.asyncio
async def test_approval_authority_must_return_full_scope_receipt():
    policy = _view(approval_required=True, approval_role="tenant_admin")
    calls = []

    async def policy_loader(tenant_id, env, application_id):
        return (policy,)

    async def approval_authority(request):
        assert isinstance(request, ApprovalVerificationRequest)
        calls.append(request)
        return _approval_receipt(request)

    checker = AccessPolicyRuntimeChecker(
        policy_loader=policy_loader, approval_authority=approval_authority,
    )
    from agent.control_plane.runtime import RuntimeAuthorizationRequest
    request = RuntimeAuthorizationRequest(
        context=_context(), tenant_id=TENANT, env="sim",
        application_version="1.0.0", operation="catalog:read",
        operation_scope=("catalog:read",), payload={}, approval_ref="approval-1",
        idempotency_key=None,
    )
    assert await checker(request) is True
    assert calls[0].resource_scope == policy.resource_scope
    with pytest.raises(ValueError):
        _approval_receipt(calls[0], approved_at=datetime.now())
    assert await checker(RuntimeAuthorizationRequest(
        context=request.context, tenant_id=TENANT, env="sim",
        application_version="1.0.0", operation=request.operation,
        operation_scope=request.operation_scope, payload={}, approval_ref="wrong",
        idempotency_key=None,
    )) is True  # authority is the independent source of approval validity

    async def bad_authority(request):
        return _approval_receipt(request, role="platform_admin")

    denied = AccessPolicyRuntimeChecker(
        policy_loader=policy_loader, approval_authority=bad_authority,
    )
    assert await denied(request) is False


@pytest.mark.asyncio
async def test_approval_receipt_binds_policy_and_exact_request_resource_context():
    policy = _view(approval_required=True, approval_role="tenant_admin")

    async def policy_loader(tenant_id, env, application_id):
        return (policy,)

    from agent.control_plane.runtime import RuntimeAuthorizationRequest
    request = RuntimeAuthorizationRequest(
        context=_context(), tenant_id=TENANT, env="sim",
        application_version="1.0.0", operation="catalog:read",
        operation_scope=("catalog:read",), payload={}, approval_ref="approval-1",
        idempotency_key=None,
    )

    async def wrong_policy(request):
        return _approval_receipt(request, policy_id="other-policy")

    async def wrong_resource(request):
        return _approval_receipt(
            request, endpoint="https://other.example.test/v1")

    assert await AccessPolicyRuntimeChecker(
        policy_loader=policy_loader, approval_authority=wrong_policy,
    )(request) is False
    assert await AccessPolicyRuntimeChecker(
        policy_loader=policy_loader, approval_authority=wrong_resource,
    )(request) is False


@pytest.mark.asyncio
async def test_loader_approval_invalid_receipt_and_secret_free_fail_closed():
    async def malformed_loader(tenant_id, env, application_id):
        raise RuntimeError("secret_ref=vault://opaque raw-token")

    checker = AccessPolicyRuntimeChecker(policy_loader=malformed_loader)
    runtime = ConnectorRuntime(
        transport=_Transport(), secret_resolver=_secret, policy_checker=checker,
    )
    with pytest.raises(AuthorizationRuntimeError) as error:
        await runtime.invoke(
            binding=_context(), tenant_id=TENANT, env="sim",
            operation="catalog:read", operation_scope=("catalog:read",),
            payload={}, application_version="1.0.0", capability=_capability(),
            connector=_connector(),
        )
    assert str(error.value) == "binding policy denied operation"
    assert "opaque" not in str(error.value)

    async def invalid_effect_loader(tenant_id, env, application_id):
        return (_view(effect="wat"),)

    assert await AccessPolicyRuntimeChecker(policy_loader=invalid_effect_loader)(
        RuntimeAuthorizationRequest(
            context=_context(), tenant_id=TENANT, env="sim",
            application_version="1.0.0", operation="catalog:read",
            operation_scope=("catalog:read",), payload={}, approval_ref=None,
            idempotency_key=None,
        )
    ) is False

    async def mutable_loader(tenant_id, env, application_id):
        return [_view()]

    assert await AccessPolicyRuntimeChecker(policy_loader=mutable_loader)(
        RuntimeAuthorizationRequest(
            context=_context(), tenant_id=TENANT, env="sim",
            application_version="1.0.0", operation="catalog:read",
            operation_scope=("catalog:read",), payload={}, approval_ref=None,
            idempotency_key=None,
        )
    ) is False

    with pytest.raises(ValueError):
        AccessPolicyRuntimeChecker(policy_loader=lambda tenant_id, env: ())
    with pytest.raises(ValueError):
        AccessPolicyRuntimeChecker(
            policy_loader=lambda tenant_id, env, application_id: (),
            approval_authority=lambda approval_ref: True,
        )


@pytest.mark.asyncio
async def test_replay_rechecks_policy_after_persistent_revoke():
    current = [_view()]

    async def policy_loader(tenant_id, env, application_id):
        return tuple(current)

    transport = _Transport(fail=True)
    runtime = ConnectorRuntime(
        transport=transport, secret_resolver=_secret,
        binding_resolver=lambda binding_id: {
            "binding": _binding(binding_id=binding_id),
            "capability": _capability(), "connector": _connector(),
            "application_version": "1.0.0",
            "resolved_data_source_id": "catalog",
            "resolved_connector_id": "catalog-api",
        },
        policy_checker=AccessPolicyRuntimeChecker(policy_loader=policy_loader),
    )
    with pytest.raises(Exception):
        await runtime.invoke(
            binding=_context(), tenant_id=TENANT, env="sim",
            operation="catalog:read", operation_scope=("catalog:read",),
            payload={}, application_version="1.0.0", capability=_capability(),
            connector=_connector(),
        )
    record = runtime.dead_letters()[0]
    current[:] = [_view(status="retired")]
    with pytest.raises(ReplayError) as error:
        await runtime.replay_dead_letter(record.dead_letter_id)
    assert str(error.value) == "dead-letter replay failed: authorization_denied"
    assert len(transport.calls) == 3


def test_receipt_requires_explicit_view_boundary_and_complete_resource_vocabulary():
    receipt = AccessPolicyReceipt.from_view(_view())
    assert receipt.effect == "allow"
    with pytest.raises(ValueError):
        AccessPolicyReceipt.from_view({"policy_id": "not-a-view"})
    with pytest.raises(ValueError):
        AccessPolicyReceipt(
            policy_id="p", application_id=APP, tenant_id=TENANT, env="sim",
            version="1.0.0", effect="allow", operation_scope=("catalog:read",),
            resource_scope=("connector_id:catalog-api",),
        )
