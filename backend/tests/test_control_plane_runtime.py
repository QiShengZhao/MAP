"""3J3 Connector & Binding runtime: authorization and failure controls."""
from datetime import datetime, timedelta, timezone

import pytest

from agent.control_plane.contracts import (
    AgentBindingContract,
    CapabilityContract,
    ConnectorContract,
)
from agent.control_plane.runtime import (
    AuthorizationRuntimeError,
    BindingContext,
    CircuitOpenError,
    ConnectorRuntime,
    ConnectorTimeoutError,
    IdempotencyError,
    ReplayError,
    RetryExhaustedError,
    SecretResolutionError,
    RuntimeAuthorizationRequest,
    TransportRuntimeError,
)


def _capability(**overrides):
    values = {
        "application_id": "mapstore",
        "name": "orders.read",
        "version": "1.0.0",
        "tenant_id": "tenant-1",
        "env": "sim",
        "access": "read",
        "operation_scope": ("orders:read",),
        "risk_level": "low",
        "approval_required": False,
    }
    values.update(overrides)
    return CapabilityContract(**values)


def _binding(**overrides):
    values = {
        "binding_id": "binding-1",
        "version": "1.0.0",
        "tenant_id": "tenant-1",
        "env": "sim",
        "application_id": "mapstore",
        "capability_name": "orders.read",
        "capability_version": "1.0.0",
        "data_source_id": "orders",
        "operation_scope": ("orders:read",),
        "expires_at": datetime.now(timezone.utc) + timedelta(hours=1),
    }
    values.update(overrides)
    return AgentBindingContract(**values)


def _connector(**overrides):
    values = {
        "connector_id": "orders-api",
        "version": "1.0.0",
        "tenant_id": "tenant-1",
        "env": "sim",
        "protocol": "data_api",
        "endpoint": "https://api.example.com/orders",
        "secret_ref": "vault://tenant-1/orders",
    }
    values.update(overrides)
    return ConnectorContract(**values)


def _context(capability=None, binding=None, connector=None, **overrides):
    values = {
        "application_version": "2.0.0",
        "resolved_data_source_id": "orders",
        "resolved_connector_id": "orders-api",
    }
    values.update(overrides)
    return BindingContext(capability or _capability(), binding or _binding(),
                          connector or _connector(), **values)


class _Transport:
    def __init__(self, outcomes=None):
        self.outcomes = list(outcomes or [{"ok": True}])
        self.calls = []
        self.connection_calls = 0

    async def request(self, **kwargs):
        self.calls.append(kwargs)
        outcome = self.outcomes.pop(0) if self.outcomes else {"ok": True}
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    async def connection_test(self, **kwargs):
        self.connection_calls += 1
        return {"healthy": True}


class _Secrets:
    def __init__(self, value="resolved-secret"):
        self.value = value
        self.refs = []

    async def resolve(self, ref):
        self.refs.append(ref)
        if isinstance(self.value, Exception):
            raise self.value
        return self.value


def _runtime(transport=None, *, context=None, secrets=None, **kwargs):
    context = context or _context()
    contexts = {context.binding.binding_id: context}
    return ConnectorRuntime(
        transport=transport or _Transport(),
        secret_resolver=secrets or _Secrets(),
        binding_resolver=lambda binding_id: contexts[binding_id],
        policy_checker=kwargs.pop("policy_checker", lambda *_args: True),
        **kwargs,
    )


@pytest.mark.asyncio
async def test_every_call_resolves_binding_authorizes_and_resolves_secret():
    transport = _Transport()
    secrets = _Secrets()
    runtime = _runtime(transport, secrets=secrets)
    result = await runtime.invoke(
        binding="binding-1", tenant_id="tenant-1", env="sim",
        operation="list", operation_scope="orders:read", payload={"limit": 1},
        application_version="2.0.0")

    assert result.payload == {"ok": True}
    assert secrets.refs == ["vault://tenant-1/orders"]
    assert transport.calls[0]["secret"] == "resolved-secret"
    assert transport.calls[0]["operation"] == "list"

    with pytest.raises(AuthorizationRuntimeError, match="tenant/env"):
        await runtime.invoke(
            binding="binding-1", tenant_id="tenant-2", env="sim",
        operation="list", operation_scope="orders:read", payload={},
        application_version="2.0.0")
    assert len(transport.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("change, message", [
    ({"revoked": True}, "revoked"),
    ({"expires_at": datetime.now(timezone.utc) - timedelta(seconds=1)}, "expired"),
    ({"operation_scope": ("orders:write",)}, "scope"),
])
async def test_revocation_expiry_and_scope_fail_before_transport(change, message):
    capability = _capability()
    context = _context(capability, _binding(**change), _connector())
    transport = _Transport()
    runtime = _runtime(transport, context=context)
    with pytest.raises(AuthorizationRuntimeError, match=message):
        await runtime.invoke(
            binding="binding-1", tenant_id="tenant-1", env="sim",
            operation="list", operation_scope="orders:read", payload={},
            application_version="2.0.0")
    assert transport.calls == []


@pytest.mark.asyncio
async def test_write_requires_approval_and_idempotency_before_secret_or_transport():
    capability = _capability(
        name="orders.update", access="write", operation_scope=("orders:write",),
        risk_level="high", approval_required=True, approval_role="admin",
        idempotency_key="{tenant_id}:{request_id}")
    binding = _binding(
        capability_name="orders.update", operation_scope=("orders:write",))
    transport = _Transport()
    secrets = _Secrets()
    runtime = _runtime(transport, context=_context(capability, binding, _connector()), secrets=secrets)

    with pytest.raises(AuthorizationRuntimeError, match="approval_ref"):
        await runtime.invoke(
            binding="binding-1", tenant_id="tenant-1", env="sim", operation="update",
            operation_scope="orders:write", payload={"status": "paid"},
            idempotency_key="req-1", application_version="2.0.0")
    assert transport.calls == [] and secrets.refs == []
    with pytest.raises(IdempotencyError):
        await runtime.invoke(
            binding="binding-1", tenant_id="tenant-1", env="sim", operation="update",
            operation_scope="orders:write", payload={"status": "paid"},
            approval_ref="approval-1", application_version="2.0.0")

    first = await runtime.invoke(
        binding="binding-1", tenant_id="tenant-1", env="sim", operation="update",
        operation_scope="orders:write", payload={"status": "paid"},
        approval_ref="approval-1", idempotency_key="req-1", application_version="2.0.0")
    second = await runtime.invoke(
        binding="binding-1", tenant_id="tenant-1", env="sim", operation="update",
        operation_scope="orders:write", payload={"status": "paid"},
        approval_ref="approval-1", idempotency_key="req-1", application_version="2.0.0")
    assert first == second and len(transport.calls) == 1
    with pytest.raises(IdempotencyError, match="different payload"):
        await runtime.invoke(
            binding="binding-1", tenant_id="tenant-1", env="sim", operation="update",
            operation_scope="orders:write", payload={"status": "refunded"},
            approval_ref="approval-1", idempotency_key="req-1", application_version="2.0.0")


@pytest.mark.asyncio
async def test_retry_is_bounded_and_timeout_is_classified():
    transport = _Transport([TimeoutError("slow"), TimeoutError("slow"), {"ok": True}])
    connector = _connector(retry={"max_attempts": 3, "backoff_ms": 0})
    context = _context(_capability(), _binding(), connector)
    runtime = _runtime(transport, context=context)
    result = await runtime.invoke(
        binding="binding-1", tenant_id="tenant-1", env="sim", operation="list",
        operation_scope="orders:read", payload={}, application_version="2.0.0")
    assert result.attempts == 3 and len(transport.calls) == 3

    failed = _Transport([TimeoutError("slow"), TimeoutError("slow")])
    connector = _connector(retry={"max_attempts": 2, "backoff_ms": 0})
    context = _context(_capability(), _binding(), connector)
    runtime = _runtime(failed, context=context, circuit_failure_threshold=5)
    with pytest.raises(RetryExhaustedError, match="2 attempt"):
        await runtime.invoke(
            binding="binding-1", tenant_id="tenant-1", env="sim", operation="list",
            operation_scope="orders:read", payload={}, application_version="2.0.0")
    assert runtime.dead_letter_records[0].attempts == 2


@pytest.mark.asyncio
async def test_circuit_breaker_opens_after_exhausted_failures_and_recovers():
    transport = _Transport([TimeoutError("slow")] * 5)
    context = _context(_capability(), _binding(), _connector(
        retry={"max_attempts": 1, "backoff_ms": 0}))
    now = [100.0]
    runtime = _runtime(transport, context=context, circuit_failure_threshold=2,
                       circuit_reset_seconds=10, clock=lambda: now[0])
    for _ in range(2):
        with pytest.raises(RetryExhaustedError):
            await runtime.invoke(
                binding="binding-1", tenant_id="tenant-1", env="sim", operation="list",
                operation_scope="orders:read", payload={}, application_version="2.0.0")
    with pytest.raises(CircuitOpenError):
        await runtime.invoke(
            binding="binding-1", tenant_id="tenant-1", env="sim", operation="list",
            operation_scope="orders:read", payload={}, application_version="2.0.0")
    assert len(transport.calls) == 2
    now[0] = 111.0
    with pytest.raises(RetryExhaustedError):
        await runtime.invoke(
        binding="binding-1", tenant_id="tenant-1", env="sim", operation="list",
            operation_scope="orders:read", payload={}, application_version="2.0.0")


@pytest.mark.asyncio
async def test_connection_test_and_dead_letter_replay_reauthorize_binding():
    transport = _Transport([TimeoutError("down")])
    context = _context(_capability(), _binding(), _connector(
        retry={"max_attempts": 1, "backoff_ms": 0}))
    contexts = {"binding-1": context}
    runtime = ConnectorRuntime(
        transport=transport, secret_resolver=_Secrets(),
        binding_resolver=lambda binding_id: contexts[binding_id],
        policy_checker=lambda *_args: True,
        circuit_failure_threshold=5)
    health = await runtime.connection_test(
        binding="binding-1", tenant_id="tenant-1", env="sim",
        operation_scope="orders:read", application_version="2.0.0")
    assert health.payload == {"healthy": True}

    with pytest.raises(RetryExhaustedError):
        await runtime.invoke(
            binding="binding-1", tenant_id="tenant-1", env="sim", operation="list",
            operation_scope="orders:read", payload={}, application_version="2.0.0")
    record = runtime.dead_letter_records[0]
    transport.outcomes.append({"replayed": True})
    replay = await runtime.replay_dead_letter(record.dead_letter_id)
    assert replay.payload == {"replayed": True} and record.replayed is True

    revoked = _context(context.capability, _binding(revoked=True), context.connector)
    contexts["binding-1"] = revoked
    with pytest.raises(ReplayError, match="authorization"):
        await runtime.replay_dead_letter(record.dead_letter_id)


@pytest.mark.asyncio
async def test_secret_resolution_failure_never_reaches_transport():
    transport = _Transport()
    runtime = _runtime(transport, secrets=_Secrets(SecretResolutionError("vault down")))
    with pytest.raises(SecretResolutionError):
        await runtime.invoke(
            binding="binding-1", tenant_id="tenant-1", env="sim", operation="list",
            operation_scope="orders:read", payload={}, application_version="2.0.0")
    assert transport.calls == []


@pytest.mark.asyncio
async def test_policy_checker_is_required_and_fail_closed_each_call():
    with pytest.raises(ValueError, match="policy_checker"):
        ConnectorRuntime(transport=_Transport(), secret_resolver=_Secrets())
    calls = []

    def checker(*args):
        calls.append(args)
        return False

    runtime = _runtime(policy_checker=checker)
    with pytest.raises(AuthorizationRuntimeError, match="policy"):
        await runtime.invoke(
            binding="binding-1", tenant_id="tenant-1", env="sim", operation="list",
            operation_scope="orders:read", payload={}, application_version="2.0.0")
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_application_version_and_resolved_source_are_exact_per_call():
    runtime = _runtime()
    with pytest.raises(AuthorizationRuntimeError, match="version is required"):
        await runtime.invoke(
            binding="binding-1", tenant_id="tenant-1", env="sim", operation="list",
            operation_scope="orders:read", payload={})
    with pytest.raises(AuthorizationRuntimeError, match="does not match"):
        await runtime.invoke(
            binding="binding-1", tenant_id="tenant-1", env="sim", operation="list",
            operation_scope="orders:read", payload={}, application_version="9.0.0")
    bad = _runtime(context=_context(resolved_data_source_id="other"))
    with pytest.raises(AuthorizationRuntimeError, match="data source"):
        await bad.invoke(
            binding="binding-1", tenant_id="tenant-1", env="sim", operation="list",
            operation_scope="orders:read", payload={}, application_version="2.0.0")


@pytest.mark.asyncio
async def test_sensitive_payload_never_enters_dlq_or_repr():
    runtime = _runtime()
    with pytest.raises(AuthorizationRuntimeError, match="sensitive"):
        await runtime.invoke(
            binding="binding-1", tenant_id="tenant-1", env="sim", operation="list",
            operation_scope="orders:read",
            payload={"nested": [{"access_token": "do-not-store"}]},
            application_version="2.0.0")
    assert runtime.dead_letter_records == ()
    assert "do-not-store" not in repr(runtime)


class _BusinessFailure(Exception):
    pass


@pytest.mark.asyncio
async def test_unknown_transport_error_is_not_retried_without_allowlist():
    failed = _Transport([_BusinessFailure("business")])
    runtime = _runtime(failed, context=_context(
        connector=_connector(retry={"max_attempts": 2, "backoff_ms": 0})))
    with pytest.raises(TransportRuntimeError) as error:
        await runtime.invoke(
            binding="binding-1", tenant_id="tenant-1", env="sim", operation="list",
            operation_scope="orders:read", payload={}, application_version="2.0.0")
    assert error.value.code == "transport_failed" and len(failed.calls) == 1

    allowed = _Transport([_BusinessFailure("business"), {"ok": True}])
    runtime = _runtime(allowed, context=_context(connector=_connector(
        retry={"max_attempts": 2, "backoff_ms": 0, "retryable_errors": ("_BusinessFailure",)})))
    result = await runtime.invoke(
        binding="binding-1", tenant_id="tenant-1", env="sim", operation="list",
        operation_scope="orders:read", payload={}, application_version="2.0.0")
    assert result.attempts == 2 and len(allowed.calls) == 2


@pytest.mark.asyncio
async def test_write_requires_idempotent_connector_and_fresh_replay_approval():
    capability = _capability(
        name="orders.update", access="write", operation_scope=("orders:write",),
        risk_level="high", approval_required=True, approval_role="admin",
        idempotency_key="request")
    binding = _binding(capability_name="orders.update", operation_scope=("orders:write",))
    unsupported = _runtime(context=_context(capability, binding,
        _connector(idempotency_supported=False)))
    with pytest.raises(IdempotencyError, match="support"):
        await unsupported.invoke(
            binding="binding-1", tenant_id="tenant-1", env="sim", operation="update",
            operation_scope="orders:write", payload={"status": "paid"},
            application_version="2.0.0", approval_ref="apr-1", idempotency_key="req-1")

    transport = _Transport([TimeoutError("down"), TimeoutError("down"), {"replayed": True}])
    runtime = _runtime(transport, context=_context(capability, binding,
        _connector(retry={"max_attempts": 1, "backoff_ms": 0})),
        circuit_failure_threshold=10)
    with pytest.raises(RetryExhaustedError):
        await runtime.invoke(
            binding="binding-1", tenant_id="tenant-1", env="sim", operation="update",
            operation_scope="orders:write", payload={"status": "paid"},
            application_version="2.0.0", approval_ref="apr-1", idempotency_key="req-1")
    record = runtime.dead_letter_records[0]
    with pytest.raises(ReplayError, match="new approval"):
        await runtime.replay_dead_letter(record.dead_letter_id)
    with pytest.raises(RetryExhaustedError):
        await runtime.invoke(
            binding="binding-1", tenant_id="tenant-1", env="sim", operation="update",
            operation_scope="orders:write", payload={"status": "paid"},
            application_version="2.0.0", approval_ref="apr-1", idempotency_key="req-1")
    assert len(runtime.dead_letter_records) == 2
    result = await runtime.replay_dead_letter(record.dead_letter_id, approval_ref="apr-2")
    assert result.payload == {"replayed": True}


@pytest.mark.asyncio
async def test_policy_checker_receives_endpoint_source_and_approval_context():
    seen = []

    def checker(request):
        seen.append(request)
        return (
            isinstance(request, RuntimeAuthorizationRequest)
            and request.context.connector.connector_id == "orders-api"
            and request.context.resolved_data_source_id == "orders"
            and request.context.connector.endpoint == "https://api.example.com/orders"
            and request.approval_ref == "approval-evidence-1"
        )

    capability = _capability(
        name="orders.update", access="write", operation_scope=("orders:write",),
        risk_level="high", approval_required=True, approval_role="admin",
        idempotency_key="request")
    binding = _binding(capability_name="orders.update", operation_scope=("orders:write",))
    runtime = _runtime(context=_context(capability, binding, _connector()),
                       policy_checker=checker)
    with pytest.raises(AuthorizationRuntimeError, match="policy"):
        await runtime.invoke(
            binding="binding-1", tenant_id="tenant-1", env="sim", operation="update",
            operation_scope="orders:write", payload={"status": "paid"},
            application_version="2.0.0", approval_ref="forged-ref", idempotency_key="r1")
    assert seen and seen[0].operation == "update"
    assert runtime.dead_letter_records == ()


@pytest.mark.asyncio
async def test_same_idempotency_key_isolated_by_app_binding_operation_and_connector():
    first_cap = _capability(application_id="app-a", access="write",
                            name="shared.write", operation_scope=("orders:write",),
                            idempotency_key="request")
    first_binding = _binding(application_id="app-a", capability_name="shared.write",
                             operation_scope=("orders:write",), binding_id="binding-a")
    first_connector = _connector(connector_id="connector-a")
    second_cap = _capability(application_id="app-b", access="write",
                             name="shared.write", operation_scope=("orders:write",),
                             idempotency_key="request")
    second_binding = _binding(application_id="app-b", capability_name="shared.write",
                              operation_scope=("orders:write",), binding_id="binding-b")
    second_connector = _connector(connector_id="connector-b")
    contexts = {
        "binding-a": _context(first_cap, first_binding, first_connector,
                               resolved_connector_id="connector-a"),
        "binding-b": _context(second_cap, second_binding, second_connector,
                               resolved_connector_id="connector-b"),
    }
    transport = _Transport([{"app": "a"}, {"app": "b"}])
    runtime = ConnectorRuntime(
        transport=transport, secret_resolver=_Secrets(),
        binding_resolver=lambda binding_id: contexts[binding_id],
        policy_checker=lambda request: True)
    first = await runtime.invoke(
        binding="binding-a", tenant_id="tenant-1", env="sim", operation="write-a",
        operation_scope="orders:write", payload={"v": 1}, application_version="2.0.0",
        idempotency_key="same")
    second = await runtime.invoke(
        binding="binding-b", tenant_id="tenant-1", env="sim", operation="write-b",
        operation_scope="orders:write", payload={"v": 1}, application_version="2.0.0",
        idempotency_key="same")
    assert first.payload == {"app": "a"} and second.payload == {"app": "b"}
    assert len(transport.calls) == 2
