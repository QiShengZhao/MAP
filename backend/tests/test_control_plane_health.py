"""3J5 health, alerts, and unavailable-control-plane cache tests."""

from datetime import datetime, timedelta, timezone

import pytest

from agent.control_plane.contracts import (
    AgentBindingContract, CapabilityContract,
)
from agent.control_plane.health import (
    HealthAlert, HealthCacheDenied, HealthAggregator, ProbeResult,
)


UTC = timezone.utc


def _capability(*, access="read"):
    return CapabilityContract(
        application_id="orders", name="orders.read" if access == "read" else "orders.write",
        version="1.0.0", tenant_id="tenant-1", env="sim", access=access,
        operation_scope=("orders:read",) if access == "read" else ("orders:write",),
        risk_level="low", approval_required=access == "write",
        approval_role="tenant_admin" if access == "write" else None,
        idempotency_key="orders-write" if access == "write" else None,
    )


def _binding(*, access="read", expires_at=None, revoked=False):
    return AgentBindingContract(
        binding_id="binding-1", version="1.0.0", tenant_id="tenant-1",
        env="sim", application_id="orders",
        capability_name="orders.read" if access == "read" else "orders.write",
        capability_version="1.0.0", data_source_id="orders-db",
        operation_scope=("orders:read",) if access == "read" else ("orders:write",),
        expires_at=expires_at or datetime.now(UTC) + timedelta(hours=1),
        approval_ref="approval-1" if access == "read" else "approval-write",
        revoked=revoked,
    )


def test_probe_aggregation_p95_error_timeout_freshness_and_circuit():
    now = datetime(2026, 8, 24, 12, 0, tzinfo=UTC)
    service = HealthAggregator(clock=lambda: now, failure_threshold=2,
                               availability_checker=lambda: True)
    for latency, status in ((100, "success"), (200, "success"),
                            (300, "error"), (400, "timeout"), (500, "success")):
        service.record_probe(ProbeResult(
            target_id="connector-1", tenant_id="tenant-1", env="sim",
            version="1.0.0", status=status, latency_ms=latency,
            observed_at=now - timedelta(seconds=10)))
    snapshot = service.snapshot("connector-1", tenant_id="tenant-1", env="sim",
                                version="1.0.0")
    assert snapshot.total == 5
    assert snapshot.p95_latency_ms == 500
    assert snapshot.error_rate == pytest.approx(0.4)
    assert snapshot.timeout_count == 1
    assert snapshot.last_success == now - timedelta(seconds=10)
    assert snapshot.freshness_seconds == pytest.approx(10.0)
    assert snapshot.circuit_state == "closed"
    service.record_probe(ProbeResult(
        target_id="connector-1", tenant_id="tenant-1", env="sim",
        version="1.0.0", status="error", latency_ms=10, observed_at=now))
    service.record_probe(ProbeResult(
        target_id="connector-1", tenant_id="tenant-1", env="sim",
        version="1.0.0", status="error", latency_ms=10, observed_at=now))
    assert service.snapshot("connector-1", tenant_id="tenant-1", env="sim",
                            version="1.0.0").circuit_state == "open"
    with pytest.raises(ValueError, match="unknown status"):
        service.record_probe(ProbeResult(
            target_id="connector-1", tenant_id="tenant-1", env="sim",
            version="1.0.0", status="unknown", latency_ms=1, observed_at=now))


def test_probe_versions_are_isolated_and_failures_auto_alert_once():
    now = datetime(2026, 8, 24, 12, 0, tzinfo=UTC)
    service = HealthAggregator(clock=lambda: now, failure_threshold=2,
                               availability_checker=lambda: True)
    for version in ("1.0.0", "2.0.0"):
        service.record_probe(ProbeResult(
            target_id="connector-1", tenant_id="tenant-1", env="sim",
            version=version, status="error", latency_ms=10, observed_at=now))
        service.record_probe(ProbeResult(
            target_id="connector-1", tenant_id="tenant-1", env="sim",
            version=version, status="error", latency_ms=20, observed_at=now))
        service.record_probe(ProbeResult(
            target_id="connector-1", tenant_id="tenant-1", env="sim",
            version=version, status="error", latency_ms=30, observed_at=now))
    assert service.snapshot("connector-1", tenant_id="tenant-1", env="sim",
                            version="1.0.0").total == 3
    assert service.snapshot("connector-1", tenant_id="tenant-1", env="sim",
                            version="2.0.0").total == 3
    alerts = service.query_alerts(rule="consecutive_failures")
    assert len(alerts) == 2
    assert {item.version for item in alerts} == {"1.0.0", "2.0.0"}


def test_alert_thresholds_and_counts_are_validated():
    service = HealthAggregator(availability_checker=lambda: True)
    with pytest.raises(ValueError, match="non-negative"):
        service.record_consecutive_failure(
            target_id="c1", tenant_id="tenant-1", env="sim",
            consecutive_failures=-1, threshold=1)
    with pytest.raises(ValueError, match="positive"):
        service.record_consecutive_failure(
            target_id="c1", tenant_id="tenant-1", env="sim",
            consecutive_failures=1, threshold=0)
    with pytest.raises(ValueError, match="non-negative"):
        service.record_dead_letter_backlog(
            target_id="c1", tenant_id="tenant-1", env="sim",
            backlog_size=-1, threshold=1)
    with pytest.raises(ValueError, match="positive"):
        service.record_dead_letter_backlog(
            target_id="c1", tenant_id="tenant-1", env="sim",
            backlog_size=1, threshold=0)


def test_alert_rules_are_queryable_and_secret_free():
    service = HealthAggregator(availability_checker=lambda: True)
    service.record_binding_change(
        binding_id="b1", tenant_id="tenant-1", env="sim", effective=False,
        payload={"secret_ref": "vault://do-not-store", "change": "scope"})
    service.record_revocation(
        binding_id="b1", tenant_id="tenant-1", env="sim", effective=False)
    service.record_consecutive_failure(
        target_id="c1", tenant_id="tenant-1", env="sim", consecutive_failures=3,
        threshold=3)
    service.record_dead_letter_backlog(
        target_id="c1", tenant_id="tenant-1", env="sim", backlog_size=10,
        threshold=5, payload={"token": "raw"})
    alerts = service.query_alerts(tenant_id="tenant-1", env="sim")
    assert {item.rule for item in alerts} == {
        "binding_change", "revocation_not_effective", "consecutive_failures",
        "dead_letter_backlog",
    }
    assert all("secret_ref" not in repr(item) and "raw" not in repr(item)
               for item in alerts)
    with pytest.raises(ValueError, match="unknown rule"):
        service.record_alert(rule="not-a-rule", tenant_id="tenant-1", env="sim")


def test_unavailable_control_plane_caches_only_approved_read_binding():
    now = datetime(2026, 8, 24, 12, 0, tzinfo=UTC)
    availability = {"value": True}
    service = HealthAggregator(clock=lambda: now,
                               availability_checker=lambda: availability["value"])
    capability = _capability()
    binding = _binding(expires_at=now + timedelta(hours=1))
    service.cache_read_binding(capability, binding, revocation_epoch=4,
                               revoked_marker="active")
    with pytest.raises(HealthCacheDenied, match="downgrade"):
        service.cache_read_binding(
            capability.model_copy(update={"version": "0.9.0"}),
            binding.model_copy(update={"version": "0.9.0",
                                       "capability_version": "0.9.0"}),
            revocation_epoch=4, revoked_marker="active")
    # The caller's mutable contract objects cannot rewrite the cached scope or
    # revocation state after the control plane becomes unavailable.
    capability.tenant_id = "attacker"
    binding.tenant_id = "attacker"
    binding.revoked = True
    availability["value"] = False
    with pytest.raises(HealthCacheDenied, match="available"):
        service.cache_read_binding(capability, binding)
    cached = service.get_cached_read_binding(
        "binding-1", tenant_id="tenant-1",
        env="sim", version="1.0.0", operation_scope=("orders:read",),
        revocation_epoch=4, revoked_marker="active", capability_version="1.0.0")
    assert cached.binding_id == "binding-1"
    cached.revoked = True
    cached.tenant_id = "attacker"
    cached_again = service.get_cached_read_binding(
        "binding-1", tenant_id="tenant-1", env="sim", version="1.0.0",
        operation_scope=("orders:read",), revocation_epoch=4,
        revoked_marker="active", capability_version="1.0.0")
    assert cached_again.tenant_id == "tenant-1" and not cached_again.revoked
    availability["value"] = True
    with pytest.raises(HealthCacheDenied, match="available"):
        service.get_cached_read_binding(
            "binding-1", tenant_id="tenant-1",
            env="sim", version="1.0.0", operation_scope=("orders:read",),
            revocation_epoch=4, revoked_marker="active", capability_version="1.0.0")
    availability["value"] = False
    with pytest.raises(HealthCacheDenied, match="scope|not cached"):
        service.get_cached_read_binding(
            "binding-1", tenant_id="other",
            env="sim", version="1.0.0", operation_scope=("orders:read",),
            revocation_epoch=4, revoked_marker="active", capability_version="1.0.0")
    with pytest.raises(HealthCacheDenied, match="epoch|marker"):
        service.get_cached_read_binding(
            "binding-1", tenant_id="tenant-1",
            env="sim", version="1.0.0", operation_scope=("orders:read",),
            revocation_epoch=5, revoked_marker="active", capability_version="1.0.0")
    with pytest.raises(HealthCacheDenied, match="expired"):
        service.get_cached_read_binding(
            "binding-1", tenant_id="tenant-1",
            env="sim", version="1.0.0", operation_scope=("orders:read",),
            revocation_epoch=4, revoked_marker="active",
            capability_version="1.0.0",
            now=now + timedelta(hours=2))


def test_cache_rejects_write_revoked_and_unapproved_bindings():
    service = HealthAggregator(availability_checker=lambda: True)
    with pytest.raises(HealthCacheDenied, match="read"):
        service.cache_read_binding(_capability(access="write"), _binding(access="write"))
    with pytest.raises(HealthCacheDenied, match="revoked"):
        service.cache_read_binding(_capability(), _binding(revoked=True))
    unapproved = _binding()
    unapproved = unapproved.model_copy(update={"approval_ref": None})
    with pytest.raises(HealthCacheDenied, match="approved"):
        service.cache_read_binding(_capability(), unapproved)


def test_expiry_and_scope_are_checked_on_cache_hit_and_metrics_are_redacted():
    metrics = []
    service = HealthAggregator(metric_sink=metrics.append,
                               availability_checker=lambda: False)
    service.record_probe(ProbeResult(
        target_id="c1", tenant_id="tenant-1", env="sim", version="1",
        status="success", latency_ms=1, observed_at=datetime.now(UTC),
        metadata={"secret_ref": "vault://hidden"}))
    assert metrics and "secret_ref" not in repr(metrics[-1])
    with pytest.raises(HealthCacheDenied, match="not cached"):
        service.get_cached_read_binding(
            "missing", tenant_id="tenant-1",
            env="sim", version="2", operation_scope=("read",),
            revocation_epoch=0, revoked_marker="active", capability_version="2")
