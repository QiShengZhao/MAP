"""Control-plane health, alert, and degraded-mode cache policy (3J5).

This module is intentionally pure in-memory policy.  It aggregates caller
supplied probe results and stores only validated, secret-free summaries.  It
does not schedule probes, call external monitoring, execute transactions, or
participate in the trading path.
"""
from __future__ import annotations

import math
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Mapping

from agent.control_plane.contracts import (
    AgentBindingContract, CapabilityContract, ContractEnvironment,
    ContractValidationError, assert_binding_allowed,
)


class HealthError(ValueError):
    """Base health policy error."""


class HealthCacheDenied(HealthError):
    """A degraded-mode cache read/write is unsafe or out of scope."""


_PROBE_STATUSES = frozenset({"success", "error", "timeout"})
_CIRCUIT_STATES = frozenset({"closed", "open", "half_open"})
_ALERT_RULES = frozenset({
    "binding_change", "revocation_not_effective", "consecutive_failures",
    "dead_letter_backlog",
})
_SEVERITIES = frozenset({"info", "warning", "critical"})
_SECRET_KEYS = frozenset({
    "secret_ref", "secret", "token", "password", "passwd", "api_key",
    "apikey", "access_key", "private_key", "client_secret", "credential",
    "credentials", "authorization", "bearer",
})


def _known(value: Any, allowed: Iterable[str], field_name: str) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise HealthError(f"unknown {field_name}: {value!r}")
    return value


def _scope(tenant_id: Any, env: Any) -> tuple[str, ContractEnvironment]:
    if not isinstance(tenant_id, str) or not tenant_id.strip():
        raise HealthError("tenant_id is required")
    if env not in {"sim", "prod"}:
        raise HealthError(f"unknown env: {env!r}")
    return tenant_id.strip(), env


def _redact(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): _redact(nested)
            for key, nested in value.items()
            if str(key).strip().lower().replace("-", "_") not in _SECRET_KEYS
        }
    if isinstance(value, (list, tuple, set)):
        return [_redact(item) for item in value]
    return value


def _now(value: datetime | None, clock: Callable[[], datetime]) -> datetime:
    current = value or clock()
    if current.tzinfo is None or current.utcoffset() is None:
        raise HealthError("clock/current time must be timezone-aware")
    return current


def _version_key(value: str) -> tuple[Any, ...]:
    import re
    return tuple(int(part) if part.isdigit() else part
                 for part in re.findall(r"\d+|\D+", value))


@dataclass(frozen=True)
class ProbeResult:
    target_id: str
    tenant_id: str
    env: ContractEnvironment
    version: str
    status: str
    latency_ms: float
    observed_at: datetime
    error_code: str | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.target_id, str) or not self.target_id.strip():
            raise HealthError("target_id is required")
        _scope(self.tenant_id, self.env)
        if not isinstance(self.version, str) or not self.version.strip():
            raise HealthError("version is required")
        _known(self.status, _PROBE_STATUSES, "status")
        if not isinstance(self.latency_ms, (int, float)) or not math.isfinite(self.latency_ms) or self.latency_ms < 0:
            raise HealthError("latency_ms must be a finite non-negative number")
        if self.observed_at.tzinfo is None or self.observed_at.utcoffset() is None:
            raise HealthError("observed_at must be timezone-aware")


@dataclass(frozen=True)
class HealthSnapshot:
    target_id: str
    tenant_id: str
    env: ContractEnvironment
    version: str
    total: int
    p95_latency_ms: float
    error_rate: float
    timeout_count: int
    consecutive_failures: int
    circuit_state: str
    last_success: datetime | None
    freshness_seconds: float | None


@dataclass(frozen=True)
class HealthAlert:
    rule: str
    tenant_id: str
    env: ContractEnvironment
    target_id: str
    version: str | None
    severity: str
    observed_at: datetime
    payload: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class _CachedBinding:
    capability: CapabilityContract
    binding: AgentBindingContract
    revocation_epoch: int
    revoked_marker: str


class HealthAggregator:
    """Probe metrics, queryable alert rules, and safe read-only cache."""

    def __init__(
        self, *, clock: Callable[[], datetime] | None = None,
        metric_sink: Callable[[HealthSnapshot], Any] | None = None,
        alert_sink: Callable[[HealthAlert], Any] | None = None,
        availability_checker: Callable[[], bool],
        failure_threshold: int = 3,
    ) -> None:
        if not isinstance(failure_threshold, int) or failure_threshold < 1:
            raise HealthError("failure_threshold must be positive")
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        if not callable(availability_checker):
            raise HealthError("availability_checker is required")
        self.availability_checker = availability_checker
        self.metric_sink = metric_sink
        self.alert_sink = alert_sink
        self.failure_threshold = failure_threshold
        self._probes: dict[tuple[str, str, str, str], list[ProbeResult]] = {}
        self._circuit: dict[tuple[str, str, str, str], str] = {}
        self._consecutive: dict[tuple[str, str, str, str], int] = {}
        self._failure_alerted: set[tuple[str, str, str, str]] = set()
        self._alerts: list[HealthAlert] = []
        self._cache: dict[tuple[str, str, str], _CachedBinding] = {}

    @staticmethod
    def _key(target_id: str, tenant_id: str, env: str, version: str) -> tuple[str, str, str, str]:
        tenant_id, env = _scope(tenant_id, env)
        if not isinstance(target_id, str) or not target_id.strip():
            raise HealthError("target_id is required")
        if not isinstance(version, str) or not version.strip():
            raise HealthError("version is required")
        return target_id.strip(), tenant_id, env, version.strip()

    def record_probe(self, result: ProbeResult) -> HealthSnapshot:
        key = self._key(result.target_id, result.tenant_id, result.env,
                        result.version)
        self._probes.setdefault(key, []).append(result)
        if result.status == "success":
            self._consecutive[key] = 0
            self._circuit[key] = "closed"
        else:
            self._consecutive[key] = self._consecutive.get(key, 0) + 1
            if self._consecutive[key] >= self.failure_threshold:
                self._circuit[key] = "open"
            else:
                self._circuit.setdefault(key, "closed")
        snapshot = self.snapshot(result.target_id, tenant_id=result.tenant_id,
                                 env=result.env, version=result.version)
        if (self._consecutive[key] >= self.failure_threshold
                and key not in self._failure_alerted):
            self.record_alert(
                rule="consecutive_failures", tenant_id=result.tenant_id,
                env=result.env, target_id=result.target_id,
                version=result.version, severity="critical",
                observed_at=result.observed_at,
                payload={"consecutive_failures": self._consecutive[key],
                         "threshold": self.failure_threshold})
            self._failure_alerted.add(key)
        if result.status == "success":
            self._failure_alerted.discard(key)
        if self.metric_sink is not None:
            self.metric_sink(snapshot)
        return snapshot

    def set_circuit_state(self, *, target_id: str, tenant_id: str, env: str,
                          version: str,
                          state: str) -> None:
        _known(state, _CIRCUIT_STATES, "circuit state")
        self._circuit[self._key(target_id, tenant_id, env, version)] = state

    def snapshot(self, target_id: str, *, tenant_id: str, env: str,
                 version: str,
                 now: datetime | None = None) -> HealthSnapshot:
        key = self._key(target_id, tenant_id, env, version)
        rows = self._probes.get(key)
        if not rows:
            raise HealthError("no probe results for target")
        current = _now(now, self.clock)
        latencies = sorted(row.latency_ms for row in rows)
        rank = max(1, math.ceil(0.95 * len(latencies)))
        p95 = float(latencies[rank - 1])
        successes = [row.observed_at for row in rows if row.status == "success"]
        last_success = max(successes) if successes else None
        freshness = (max(0.0, (current - last_success).total_seconds())
                     if last_success is not None else None)
        return HealthSnapshot(
            target_id=key[0], tenant_id=key[1], env=key[2],
            version=key[3], total=len(rows), p95_latency_ms=p95,
            error_rate=sum(row.status != "success" for row in rows) / len(rows),
            timeout_count=sum(row.status == "timeout" for row in rows),
            consecutive_failures=self._consecutive.get(key, 0),
            circuit_state=self._circuit.get(key, "closed"),
            last_success=last_success, freshness_seconds=freshness)

    def record_alert(
        self, *, rule: str, tenant_id: str, env: str, target_id: str = "",
        version: str | None = None,
        severity: str = "warning", payload: Mapping[str, Any] | None = None,
        observed_at: datetime | None = None,
    ) -> HealthAlert:
        _known(rule, _ALERT_RULES, "rule")
        _known(severity, _SEVERITIES, "severity")
        tenant_id, env = _scope(tenant_id, env)
        current = _now(observed_at, self.clock)
        alert = HealthAlert(
            rule=rule, tenant_id=tenant_id, env=env,
            target_id=target_id, version=version, severity=severity, observed_at=current,
            payload=_redact(payload or {}))
        self._alerts.append(alert)
        if self.alert_sink is not None:
            self.alert_sink(alert)
        return alert

    def record_binding_change(self, *, binding_id: str, tenant_id: str,
                              env: str, effective: bool,
                              payload: Mapping[str, Any] | None = None) -> HealthAlert:
        return self.record_alert(
            rule="binding_change", tenant_id=tenant_id, env=env,
            target_id=binding_id, severity="info" if effective else "warning",
            payload={**(payload or {}), "effective": effective})

    def record_revocation(self, *, binding_id: str, tenant_id: str, env: str,
                          effective: bool) -> HealthAlert | None:
        if effective:
            return None
        return self.record_alert(
            rule="revocation_not_effective", tenant_id=tenant_id, env=env,
            target_id=binding_id, severity="critical",
            payload={"effective": effective})

    def record_consecutive_failure(self, *, target_id: str, tenant_id: str,
                                   env: str, consecutive_failures: int,
                                   threshold: int) -> HealthAlert | None:
        if (not isinstance(consecutive_failures, int)
                or isinstance(consecutive_failures, bool)
                or consecutive_failures < 0):
            raise HealthError("consecutive_failures must be non-negative")
        if not isinstance(threshold, int) or isinstance(threshold, bool) or threshold < 1:
            raise HealthError("failure threshold must be positive")
        if consecutive_failures < threshold:
            return None
        return self.record_alert(
            rule="consecutive_failures", tenant_id=tenant_id, env=env,
            target_id=target_id, severity="critical",
            payload={"consecutive_failures": consecutive_failures,
                     "threshold": threshold})

    def record_dead_letter_backlog(self, *, target_id: str, tenant_id: str,
                                   env: str, backlog_size: int, threshold: int,
                                   payload: Mapping[str, Any] | None = None) -> HealthAlert | None:
        if not isinstance(backlog_size, int) or isinstance(backlog_size, bool) or backlog_size < 0:
            raise HealthError("backlog_size must be non-negative")
        if not isinstance(threshold, int) or isinstance(threshold, bool) or threshold < 1:
            raise HealthError("backlog threshold must be positive")
        if backlog_size < threshold:
            return None
        return self.record_alert(
            rule="dead_letter_backlog", tenant_id=tenant_id, env=env,
            target_id=target_id, severity="critical",
            payload={**(payload or {}), "backlog_size": backlog_size,
                     "threshold": threshold})

    def query_alerts(self, *, tenant_id: str | None = None,
                     env: str | None = None, rule: str | None = None,
                     target_id: str | None = None) -> tuple[HealthAlert, ...]:
        if rule is not None:
            _known(rule, _ALERT_RULES, "rule")
        if tenant_id is not None or env is not None:
            if tenant_id is None or env is None:
                raise HealthError("tenant_id and env must be supplied together")
            tenant_id, env = _scope(tenant_id, env)
        return tuple(item for item in self._alerts
                     if (tenant_id is None or item.tenant_id == tenant_id)
                     and (env is None or item.env == env)
                     and (rule is None or item.rule == rule)
                     and (target_id is None or item.target_id == target_id))

    @staticmethod
    def _epoch(value: Any) -> int:
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise HealthCacheDenied("revocation_epoch must be a non-negative integer")
        return value

    @staticmethod
    def _marker(value: Any) -> str:
        if not isinstance(value, str) or not value.strip():
            raise HealthCacheDenied("revoked_marker is required")
        return value

    def _availability(self) -> bool:
        try:
            available = self.availability_checker()
        except Exception as exc:
            raise HealthCacheDenied("control-plane availability is unknown") from exc
        if type(available) is not bool:
            raise HealthCacheDenied("control-plane availability must be boolean")
        return available

    def cache_read_binding(
        self, capability: CapabilityContract, binding: AgentBindingContract,
        *, revocation_epoch: int = 0, revoked_marker: str = "active",
        now: datetime | None = None,
    ) -> AgentBindingContract:
        if not self._availability():
            raise HealthCacheDenied("cache population is only for available control plane")
        capability_snapshot = deepcopy(capability)
        binding_snapshot = deepcopy(binding)
        if capability_snapshot.access != "read":
            raise HealthCacheDenied("only read bindings may be cached")
        if binding_snapshot.revoked:
            raise HealthCacheDenied("revoked binding cannot be cached")
        if not binding_snapshot.approval_ref:
            raise HealthCacheDenied("only approved bindings may be cached")
        self._epoch(revocation_epoch)
        self._marker(revoked_marker)
        current = _now(now, self.clock)
        try:
            assert_binding_allowed(capability_snapshot, binding_snapshot, now=current)
        except ContractValidationError as exc:
            raise HealthCacheDenied(str(exc)) from exc
        key = (binding_snapshot.tenant_id, binding_snapshot.env, binding_snapshot.binding_id)
        existing = self._cache.get(key)
        if existing and (
                _version_key(binding_snapshot.version) < _version_key(existing.binding.version)
                or _version_key(capability_snapshot.version) < _version_key(existing.capability.version)):
            raise HealthCacheDenied("ordinary cache warmup cannot downgrade version")
        self._cache[key] = _CachedBinding(
            capability=capability_snapshot, binding=binding_snapshot,
            revocation_epoch=revocation_epoch, revoked_marker=revoked_marker)
        return deepcopy(binding_snapshot)

    def get_cached_read_binding(
        self, binding_id: str, *,
        tenant_id: str, env: str, version: str, operation_scope: Iterable[str],
        revocation_epoch: int, revoked_marker: str, revoked: bool = False,
        capability_version: str,
        now: datetime | None = None,
    ) -> AgentBindingContract:
        if self._availability():
            raise HealthCacheDenied("cache is only usable while control plane is unavailable")
        current = _now(now, self.clock)
        tenant_id, env = _scope(tenant_id, env)
        epoch = self._epoch(revocation_epoch)
        marker = self._marker(revoked_marker)
        if not isinstance(capability_version, str) or not capability_version.strip():
            raise HealthCacheDenied("capability_version is required")
        entry = self._cache.get((tenant_id, env, binding_id))
        if entry is None:
            raise HealthCacheDenied("binding is not cached")
        binding = entry.binding
        if binding.revoked or revoked:
            raise HealthCacheDenied("binding is revoked")
        if binding.tenant_id != tenant_id or binding.env != env:
            raise HealthCacheDenied("cached binding scope does not match")
        if binding.version != version:
            raise HealthCacheDenied("cached binding version does not match")
        if binding.capability_version != capability_version:
            raise HealthCacheDenied("cached capability version does not match")
        if isinstance(operation_scope, str):
            raise HealthCacheDenied("cached binding operation scope is malformed")
        requested = tuple(operation_scope)
        if not requested or not set(requested).issubset(set(binding.operation_scope)):
            raise HealthCacheDenied("cached binding operation scope does not match")
        if entry.revocation_epoch != epoch or entry.revoked_marker != marker:
            raise HealthCacheDenied("cached binding revocation epoch/marker is stale")
        try:
            assert_binding_allowed(entry.capability, binding, now=current)
        except ContractValidationError as exc:
            reason = "cached binding expired" if "expired" in str(exc) else str(exc)
            raise HealthCacheDenied(reason) from exc
        return deepcopy(binding)


__all__ = [
    "HealthAlert", "HealthAggregator", "HealthCacheDenied", "HealthError",
    "HealthSnapshot", "ProbeResult",
]
