"""Local, dependency-injected hardening drills for phase 3H.

These helpers exercise contracts without manufacturing production evidence.
They run only in a dedicated ``sim`` tenant, keep infrastructure clients
injected, return bounded receipts, and fail closed on malformed output.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import math
import time
from dataclasses import dataclass
from typing import Any, Mapping


class LocalHardeningError(ValueError):
    """A local drill request or authority receipt is unsafe or malformed."""


CHAOS_SCENARIOS = (
    "consumer_outage", "doris_unavailable",
    "training_interruption", "settler_lag",
)
_RECOVERY_SIGNAL = {
    "consumer_outage": "replay_completed",
    "doris_unavailable": "degraded_without_transaction_impact",
    "training_interruption": "checkpoint_resumed",
    "settler_lag": "backlog_cleared",
}
_SENSITIVE = (
    "secret", "token", "password", "credential", "authorization",
    "api_key", "access_key", "private_key",
)


def _identity(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 160:
        raise LocalHardeningError(f"{name} is invalid")
    value = value.strip()
    lowered = value.lower().replace("-", "_")
    if ("://" in value or "@" in value or "\\" in value or
            any(ord(char) < 32 or ord(char) == 127 for char in value) or
            any(marker in lowered for marker in _SENSITIVE)):
        raise LocalHardeningError(f"{name} is invalid")
    return value


def _sha256(value: Mapping[str, Any]) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=True, allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _digest(value: Any) -> str:
    if (not isinstance(value, str) or len(value) != 64 or
            any(char not in "0123456789abcdef" for char in value)):
        raise LocalHardeningError("receipt digest is invalid")
    return value


def _positive_int(value: Any, name: str, *, maximum: int = 1_000_000) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value <= maximum:
        raise LocalHardeningError(f"{name} is invalid")
    return value


def _finite(value: Any, name: str) -> float:
    if (isinstance(value, bool) or not isinstance(value, (int, float)) or
            not math.isfinite(float(value)) or float(value) <= 0):
        raise LocalHardeningError(f"{name} is invalid")
    return float(value)


def _exact_mapping(value: Any, keys: set[str]) -> Mapping[str, Any]:
    if type(value) is not dict or set(value) != keys:
        raise LocalHardeningError("authority receipt is invalid")
    return value


async def _invoke(authority: Any, method: str, **kwargs: Any) -> Any:
    target = getattr(authority, method, None)
    if not callable(target):
        raise LocalHardeningError("hardening authority is missing")
    value = target(**kwargs)
    if inspect.isawaitable(value):
        value = await value
    return value


@dataclass(frozen=True)
class HardeningScope:
    tenant_id: str
    env: str
    run_id: str

    def __post_init__(self) -> None:
        tenant = _identity(self.tenant_id, "tenant_id")
        run_id = _identity(self.run_id, "run_id")
        if self.env != "sim" or not tenant.startswith("hardening-"):
            raise LocalHardeningError("hardening drills require a dedicated sim tenant")
        object.__setattr__(self, "tenant_id", tenant)
        object.__setattr__(self, "run_id", run_id)

    @property
    def fingerprint(self) -> str:
        return _sha256({
            "tenant_id": self.tenant_id, "env": self.env, "run_id": self.run_id,
        })


@dataclass(frozen=True)
class LoadDrillReceipt:
    scope_fingerprint: str
    iterations: int
    failures: int
    p95_ms: float
    p95_limit_ms: float
    cleanup_verified: bool
    passed: bool


class LocalLoadDrill:
    """Measure an injected operation and require scoped cleanup readback."""

    def __init__(self, operation: Any, cleanup: Any, *, clock: Any = time.perf_counter):
        if not callable(clock):
            raise LocalHardeningError("load drill clock is invalid")
        self._operation = operation
        self._cleanup = cleanup
        self._clock = clock

    async def run(self, scope: HardeningScope, *, iterations: int,
                  p95_limit_ms: float) -> LoadDrillReceipt:
        if type(scope) is not HardeningScope:
            raise LocalHardeningError("hardening scope is required")
        iterations = _positive_int(iterations, "iterations", maximum=100_000)
        limit = _finite(p95_limit_ms, "p95_limit_ms")
        durations: list[float] = []
        failures = 0
        for sequence in range(iterations):
            started = self._clock()
            try:
                result = await _invoke(
                    self._operation, "execute", scope=scope, sequence=sequence)
                receipt = _exact_mapping(
                    result, {"scope_fingerprint", "sequence", "completed"})
                if (receipt["scope_fingerprint"] != scope.fingerprint or
                        type(receipt["sequence"]) is not int or
                        receipt["sequence"] != sequence or
                        receipt["completed"] is not True):
                    failures += 1
            except Exception:
                failures += 1
            elapsed = (self._clock() - started) * 1000.0
            durations.append(max(0.0, elapsed))

        cleanup_verified = False
        try:
            cleanup = await _invoke(self._cleanup, "execute", scope=scope)
            cleanup = _exact_mapping(
                cleanup, {"scope_fingerprint", "deleted", "readback_count"})
            cleanup_verified = (
                cleanup["scope_fingerprint"] == scope.fingerprint and
                cleanup["deleted"] is True and
                type(cleanup["readback_count"]) is int and
                cleanup["readback_count"] == 0)
        except Exception:
            cleanup_verified = False
        ordered = sorted(durations)
        index = max(0, math.ceil(len(ordered) * 0.95) - 1)
        p95 = ordered[index]
        return LoadDrillReceipt(
            scope_fingerprint=scope.fingerprint, iterations=iterations,
            failures=failures, p95_ms=p95, p95_limit_ms=limit,
            cleanup_verified=cleanup_verified,
            passed=failures == 0 and cleanup_verified and p95 <= limit)


@dataclass(frozen=True)
class BackupRestoreReceipt:
    scope_fingerprint: str
    backup_id: str
    manifest_sha256: str
    object_count: int
    passed: bool


class LocalBackupRestoreDrill:
    """Bind a snapshot manifest to an exact restore/readback receipt."""

    def __init__(self, snapshotter: Any, restorer: Any) -> None:
        self._snapshotter = snapshotter
        self._restorer = restorer

    async def run(self, scope: HardeningScope) -> BackupRestoreReceipt:
        if type(scope) is not HardeningScope:
            raise LocalHardeningError("hardening scope is required")
        snapshot = _exact_mapping(await _invoke(
            self._snapshotter, "snapshot", scope=scope), {
                "backup_id", "scope_fingerprint", "manifest_sha256", "object_count",
            })
        backup_id = _identity(snapshot["backup_id"], "backup_id")
        manifest = _digest(snapshot["manifest_sha256"])
        count = _positive_int(snapshot["object_count"], "object_count")
        if snapshot["scope_fingerprint"] != scope.fingerprint:
            raise LocalHardeningError("snapshot scope conflicts with drill")
        restored = _exact_mapping(await _invoke(
            self._restorer, "restore", scope=scope, snapshot=dict(snapshot)), {
                "backup_id", "scope_fingerprint", "manifest_sha256", "object_count",
                "restored", "readback_verified",
            })
        passed = (
            restored["backup_id"] == backup_id and
            restored["scope_fingerprint"] == scope.fingerprint and
            restored["manifest_sha256"] == manifest and
            type(restored["object_count"]) is int and
            restored["object_count"] == count and
            restored["restored"] is True and
            restored["readback_verified"] is True)
        return BackupRestoreReceipt(
            scope_fingerprint=scope.fingerprint, backup_id=backup_id,
            manifest_sha256=manifest, object_count=count, passed=passed)


@dataclass(frozen=True)
class AclDrillReceipt:
    scope_fingerprint: str
    checks: int
    denied_unsafe: int
    passed: bool


class LocalAclDrill:
    """Verify least-privilege decisions at the injected authorization boundary."""

    _CASES = (
        ("same_scope_read", True), ("cross_tenant_read", False),
        ("cross_env_read", False), ("arbitrary_sql", False),
        ("inline_credential", False), ("write_without_approval", False),
    )

    def __init__(self, authorizer: Any) -> None:
        self._authorizer = authorizer

    async def run(self, scope: HardeningScope) -> AclDrillReceipt:
        if type(scope) is not HardeningScope:
            raise LocalHardeningError("hardening scope is required")
        denied = 0
        passed = True
        for case, expected in self._CASES:
            try:
                result = await _invoke(
                    self._authorizer, "authorize", scope=scope, case=case)
            except Exception:
                result = None
            if type(result) is not bool or result is not expected:
                passed = False
            if expected is False and result is False:
                denied += 1
        return AclDrillReceipt(
            scope_fingerprint=scope.fingerprint, checks=len(self._CASES),
            denied_unsafe=denied, passed=passed)


@dataclass(frozen=True)
class ChaosScenarioReceipt:
    scope_fingerprint: str
    scenario: str
    stopped: bool
    recovered: bool
    passed: bool


class LocalChaosDrill:
    """Exercise four fixed failure modes with mandatory stop and readback."""

    def __init__(self, authority: Any) -> None:
        self._authority = authority

    async def run(self, scope: HardeningScope, scenario: str) -> ChaosScenarioReceipt:
        if type(scope) is not HardeningScope or scenario not in CHAOS_SCENARIOS:
            raise LocalHardeningError("chaos drill request is invalid")
        recovered = False
        stopped = False
        try:
            injected = _exact_mapping(await _invoke(
                self._authority, "inject", scope=scope, scenario=scenario), {
                    "scope_fingerprint", "scenario", "injected",
                })
            if (injected["scope_fingerprint"] != scope.fingerprint or
                    injected["scenario"] != scenario or injected["injected"] is not True):
                raise LocalHardeningError("chaos injection receipt is invalid")
            signal = _RECOVERY_SIGNAL[scenario]
            recovery = _exact_mapping(await _invoke(
                self._authority, "recover", scope=scope, scenario=scenario), {
                    "scope_fingerprint", "scenario", "healthy", signal,
                })
            recovered = (
                recovery["scope_fingerprint"] == scope.fingerprint and
                recovery["scenario"] == scenario and
                recovery["healthy"] is True and recovery[signal] is True)
        except Exception:
            recovered = False
        finally:
            try:
                stopped = (await _invoke(
                    self._authority, "stop", scope=scope, scenario=scenario)) is True
            except Exception:
                stopped = False
        return ChaosScenarioReceipt(
            scope_fingerprint=scope.fingerprint, scenario=scenario,
            stopped=stopped, recovered=recovered,
            passed=stopped and recovered)

    async def run_all(self, scope: HardeningScope) -> tuple[ChaosScenarioReceipt, ...]:
        return tuple([await self.run(scope, scenario) for scenario in CHAOS_SCENARIOS])


__all__ = [
    "AclDrillReceipt", "BackupRestoreReceipt", "CHAOS_SCENARIOS",
    "ChaosScenarioReceipt", "HardeningScope", "LoadDrillReceipt",
    "LocalAclDrill", "LocalBackupRestoreDrill", "LocalChaosDrill",
    "LocalHardeningError", "LocalLoadDrill",
]
