"""3J4 policy/security/audit matrix (pure in-memory tests)."""

import pytest

from agent.control_plane.contracts import CapabilityContract
from agent.control_plane.policy import (
    ApprovalEvidence,
    ControlPlanePolicy,
    PolicyActor,
    PolicyDenied,
    PolicyScopeError,
    PolicyValidationError,
    ResourceAllowlist,
    redact_event_payload,
)


def _actor(role="tenant_admin", tenant_id="tenant-1", env="sim"):
    return PolicyActor(actor_id=f"{role}-1", role=role,
                       tenant_id=tenant_id, env=env)


def _capability(*, name="orders.read", access="read", risk_level="low",
                operation_scope=("orders:read",), approval_required=False,
                approval_role=None, tenant_id="tenant-1", env="sim"):
    return CapabilityContract(
        application_id="orders", name=name, version="1.0.0",
        tenant_id=tenant_id, env=env, access=access,
        operation_scope=operation_scope, risk_level=risk_level,
        approval_required=approval_required, approval_role=approval_role,
        idempotency_key="orders-write" if access == "write" else None,
    )


def test_role_and_scope_boundaries_fail_closed():
    with pytest.raises(PolicyValidationError, match="unknown role"):
        PolicyActor(actor_id="x", role="root", tenant_id="t", env="sim")
    actor = _actor()
    with pytest.raises(PolicyScopeError):
        ControlPlanePolicy.assert_scope(actor, "tenant-2", "sim")
    with pytest.raises(PolicyScopeError):
        ControlPlanePolicy.assert_scope(actor, "tenant-1", "prod")
    platform = _actor("platform_admin", tenant_id=None, env=None)
    assert ControlPlanePolicy.assert_scope(platform, "tenant-2", "prod") == (
        "tenant-2", "prod")


def test_sim_cannot_promote_to_prod_and_unknown_env_is_rejected():
    with pytest.raises(PolicyDenied, match="cannot be promoted"):
        ControlPlanePolicy.assert_environment_transition("sim", "prod")
    with pytest.raises(PolicyValidationError, match="unknown env"):
        ControlPlanePolicy.assert_environment_transition("qa", "prod")


def test_undeclared_capability_and_scope_are_denied_and_audited():
    service = ControlPlanePolicy([_capability()])
    decision = service.authorize_capability(
        _actor(), tenant_id="tenant-1", env="sim", application_id="orders",
        capability="payments.write", operation_scope=("payments:write",))
    assert not decision.allowed
    assert "not declared" in decision.reason
    assert service.events[-1].outcome == "denied"
    decision = service.authorize_capability(
        _actor(), tenant_id="tenant-1", env="sim", application_id="orders",
        capability="orders.read", operation_scope=("orders:delete",))
    assert not decision.allowed
    assert "scope" in decision.reason


def test_write_requires_approval_scope_and_matching_role():
    service = ControlPlanePolicy([_capability(
        name="orders.write", access="write", risk_level="high",
        operation_scope=("orders:write",), approval_required=True,
        approval_role="tenant_admin")])
    kwargs = dict(tenant_id="tenant-1", env="sim", application_id="orders",
                  capability="orders.write", operation_scope=("orders:write",),
                  access="write", risk_level="high", approval_required=True)
    assert not service.authorize_capability(_actor(), **kwargs).allowed
    assert not service.authorize_capability(
        _actor(), **kwargs,
        approval_evidence=ApprovalEvidence(
            approval_ref="apr-1", approver_id="platform-1",
            role="platform_admin", tenant_id="tenant-1", env="sim",
            granted=True)).allowed
    allowed = service.authorize_capability(
        _actor(), **kwargs, approval_evidence=ApprovalEvidence(
            approval_ref="apr-2", approver_id="tenant-admin-2",
            role="tenant_admin", tenant_id="tenant-1", env="sim",
            granted=True))
    assert allowed.allowed
    assert allowed.audit_event.outcome == "allowed"


def test_approval_evidence_cannot_be_forged_or_cross_scope():
    with pytest.raises(PolicyValidationError, match="approval_ref"):
        ApprovalEvidence(approval_ref="", approver_id="a", role="tenant_admin",
                         tenant_id="tenant-1", env="sim", granted=True)
    with pytest.raises(PolicyValidationError, match="approval role"):
        ApprovalEvidence(approval_ref="apr", approver_id="a", role="agent",
                         tenant_id="tenant-1", env="sim", granted=True)
    service = ControlPlanePolicy([_capability(
        name="orders.write", access="write", risk_level="high",
        operation_scope=("orders:write",), approval_required=True,
        approval_role="tenant_admin")])
    decision = service.authorize_capability(
        _actor(), tenant_id="tenant-1", env="sim", application_id="orders",
        capability="orders.write", operation_scope=("orders:write",),
        access="write", risk_level="high", approval_required=True,
        approval_evidence=ApprovalEvidence(
            approval_ref="apr-cross", approver_id="tenant-2-admin",
            role="tenant_admin", tenant_id="tenant-2", env="sim", granted=True))
    assert not decision.allowed
    assert "scope" in decision.reason


def test_data_source_endpoint_and_schema_table_field_allowlists():
    service = ControlPlanePolicy()
    allowlist = ResourceAllowlist(
        endpoints=("https://api.example.com/*",), schemas=("sales",),
        tables=("orders*",), fields=("orders.id", "orders.status"),
    )
    event = service.authorize_data_source(
        _actor(), tenant_id="tenant-1", env="sim",
        endpoint="https://api.example.com/v1", schema="sales",
        table="orders", field="orders.id", allowlist=allowlist)
    assert event.outcome == "allowed"
    with pytest.raises(PolicyDenied, match="field"):
        service.authorize_data_source(
            _actor(), tenant_id="tenant-1", env="sim",
            endpoint="https://api.example.com/v1", schema="sales",
            table="orders", field="orders.customer_email", allowlist=allowlist)
    with pytest.raises(PolicyDenied, match="read_write"):
        service.authorize_data_source(
            _actor(), tenant_id="tenant-1", env="sim",
            endpoint="https://api.example.com/v1", schema="sales",
            table="orders", field="orders.id", allowlist=allowlist,
            access_mode="read_write")
    with pytest.raises(PolicyDenied, match="read_write"):
        service.authorize_data_source(
            _actor("agent"), tenant_id="tenant-1", env="sim",
            endpoint="https://api.example.com/v1", schema="sales",
            table="orders", field="orders.id", allowlist=allowlist,
            access_mode="read_write")
    write_service = ControlPlanePolicy([_capability(
        name="orders.write", access="write", risk_level="low",
        operation_scope=("orders:write",), approval_required=True,
        approval_role="tenant_admin")])
    write_decision = write_service.authorize_capability(
        _actor(), tenant_id="tenant-1", env="sim", application_id="orders",
        capability="orders.write", operation_scope=("orders:write",),
        access="write", risk_level="low", approval_required=True,
        approval_evidence=ApprovalEvidence(
            approval_ref="apr-rw", approver_id="tenant-admin",
            role="tenant_admin", tenant_id="tenant-1", env="sim", granted=True))
    assert write_decision.allowed and write_decision.access == "write"
    assert write_service.authorize_data_source(
        _actor(), tenant_id="tenant-1", env="sim",
        endpoint="https://api.example.com/v1", schema="sales",
        table="orders", field="orders.id", allowlist=allowlist,
        access_mode="read_write", write_decision=write_decision).outcome == "allowed"
    with pytest.raises(PolicyValidationError, match="unknown access_mode"):
        service.authorize_data_source(
            _actor(), tenant_id="tenant-1", env="sim",
            endpoint="https://api.example.com/v1", schema="sales",
            table="orders", field="orders.id", allowlist=allowlist,
            access_mode="admin")


def test_event_and_trajectory_redaction_never_keeps_secret_ref():
    payload = {"secret_ref": "vault://tenant-1/key", "nested": {
        "token": "raw", "safe": "ok"}, "items": [{"password": "x"}]}
    redacted = redact_event_payload(payload)
    assert redacted == {"nested": {"safe": "ok"}, "items": [{}]}
    service = ControlPlanePolicy()
    event = service.record_config_change(
        _actor(), tenant_id="tenant-1", env="sim", payload=payload,
        lineage={"secret_ref": "vault://tenant-1/key", "dataset": "orders-v1"})
    assert "secret_ref" not in repr(event)
    assert event.payload["nested"] == {"safe": "ok"}
    assert event.lineage == {"dataset": "orders-v1"}


def test_agents_cannot_emit_governance_success_or_connection_tests():
    service = ControlPlanePolicy()
    agent = _actor("agent")
    for operation in (
        lambda: service.record_config_change(
            agent, tenant_id="tenant-1", env="sim", payload={"x": 1}),
        lambda: service.record_revocation(
            agent, tenant_id="tenant-1", env="sim", entity_id="c1"),
        lambda: service.record_secret_rotation(
            agent, tenant_id="tenant-1", env="sim", entity_id="c1", version="2"),
        lambda: service.record_connection_test(
            agent, tenant_id="tenant-1", env="sim", connector_id="c1", success=True),
    ):
        with pytest.raises(PolicyDenied):
            operation()
    # Failure telemetry remains available to the service principal.
    event = service.record_invocation_failure(
        _actor("service"), tenant_id="tenant-1", env="sim",
        capability="orders.read", error_code="timeout")
    assert event.outcome == "failure"


def test_structured_audit_events_cover_security_lifecycle():
    service = ControlPlanePolicy()
    actor = _actor()
    service.record_config_change(actor, tenant_id="tenant-1", env="sim", payload={"key": "v"})
    service.record_revocation(actor, tenant_id="tenant-1", env="sim", entity_id="connector-1")
    service.record_connection_test(actor, tenant_id="tenant-1", env="sim", connector_id="c1", success=True)
    service.record_secret_rotation(actor, tenant_id="tenant-1", env="sim", entity_id="c1", version="2")
    service.record_invocation_failure(actor, tenant_id="tenant-1", env="sim", capability="orders.read", error_code="timeout")
    assert {event.event_type for event in service.events} == {
        "config_change", "revocation", "connection_test", "secret_rotation",
        "invocation_failure",
    }
    with pytest.raises(PolicyValidationError, match="unknown event_type"):
        service._event("unknown", "x", "success", actor, "tenant-1", "sim")
