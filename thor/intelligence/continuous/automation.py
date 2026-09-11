"""Fail-closed auto-candidate/auto-experiment orchestration (3G2).

This module coordinates existing optimization, gate, pacing/budget and
experiment authorities through injected ports.  It does not implement search,
evaluation, rollout, or persistence.  The default feature flags are disabled;
accepted tasks are retained as immutable evidence when a later flag change
turns an automatic path off.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import math
import uuid
import asyncio
import re
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from numbers import Real
from typing import Any, Awaitable, Callable, Mapping, Protocol, Sequence


AUTO_CANDIDATE_ENABLED = False
AUTO_EXPERIMENT_ENABLED = False
VALID_TRIGGERS = frozenset({"drift_alert", "failure_cluster", "divergence_report"})
VALID_ENVS = frozenset({"sim", "prod"})


class AutomationError(ValueError):
    """Invalid trigger, budget, route, or adapter contract."""


class AdapterAutomationError(AutomationError):
    """An injected authority returned an unusable result or raised."""


class AutomationLedgerUnavailable(RuntimeError):
    """The restart-safe automation authority could not be reached."""


class AutomationLedgerInvalid(RuntimeError):
    """The authority returned malformed state or a malformed decision."""


def _required(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AutomationError(f"{name} is required")
    return value.strip()


def _finite(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise AutomationError(f"{name} must be finite")
    result = float(value)
    if not math.isfinite(result) or result < 0:
        raise AutomationError(f"{name} must be finite and non-negative")
    return result


def _utc(value: datetime | None = None) -> datetime:
    value = value or datetime.now(timezone.utc)
    if not isinstance(value, datetime):
        raise AutomationError("occurred_at must be a datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


_SENSITIVE = ("token", "password", "secret", "credential", "api_key", "apikey", "authorization")


def _safe(value: Any) -> Any:
    if isinstance(value, Mapping):
        output: dict[str, Any] = {}
        for key, item in value.items():
            text = str(key)
            normalized = text.lower().replace("-", "_")
            output[text] = "[REDACTED]" if any(marker in normalized for marker in _SENSITIVE) else _safe(item)
        return output
    if isinstance(value, (tuple, list)):
        return [_safe(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        if isinstance(value, str) and any(marker in value.lower() for marker in _SENSITIVE):
            return "[REDACTED]"
        return value
    return str(value)


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(_safe(value), sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


@dataclass(frozen=True)
class AutomationTrigger:
    event_id: str
    tenant_id: str
    env: str
    source: str
    version: str
    trigger: str
    occurred_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for value, name in ((self.event_id, "event_id"), (self.tenant_id, "tenant_id"),
                            (self.source, "source"), (self.version, "version")):
            _required(value, name)
        if self.env not in VALID_ENVS:
            raise AutomationError(f"unsupported env: {self.env!r}")
        if self.trigger not in VALID_TRIGGERS:
            raise AutomationError(f"unknown automation trigger: {self.trigger!r}")
        if not isinstance(self.metadata, Mapping):
            raise AutomationError("trigger metadata must be an object")
        object.__setattr__(self, "occurred_at", _utc(self.occurred_at))
        object.__setattr__(self, "metadata", _safe(dict(self.metadata)))

    @property
    def source_id(self) -> str:
        return self.source

    @property
    def source_version(self) -> str:
        return self.version

    @property
    def scope(self) -> tuple[str, str, str, str, str]:
        return self.tenant_id, self.env, self.source, self.version, self.trigger

    def lineage(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id, "tenant_id": self.tenant_id,
            "env": self.env, "source": self.source, "version": self.version,
            "trigger": self.trigger, "occurred_at": self.occurred_at.isoformat(),
        }


@dataclass(frozen=True)
class CandidateProposal:
    candidate_id: str
    payload: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _required(self.candidate_id, "candidate_id")
        if not isinstance(self.payload, Mapping):
            raise AutomationError("candidate payload must be an object")
        object.__setattr__(self, "payload", _safe(dict(self.payload)))


@dataclass(frozen=True)
class CandidateBatch:
    job_id: str
    candidates: tuple[CandidateProposal, ...]
    scope: tuple[str, str, str, str]

    def __post_init__(self) -> None:
        _required(self.job_id, "optimization job id")
        if not self.candidates:
            raise AutomationError("candidate factory produced no candidates")
        if len(self.scope) != 4 or any(not isinstance(item, str) or not item.strip() for item in self.scope):
            raise AutomationError("candidate batch scope is required")
        if len({item.candidate_id for item in self.candidates}) != len(self.candidates):
            raise AutomationError("candidate ids must be unique")
        if not all(isinstance(item, CandidateProposal) for item in self.candidates):
            raise AutomationError("candidate factory returned an invalid candidate")


@dataclass(frozen=True)
class CandidateRequest:
    trigger: AutomationTrigger
    lineage: Mapping[str, Any]
    max_candidates: int


@dataclass(frozen=True)
class GateRequest:
    trigger: AutomationTrigger
    job_id: str
    candidate: CandidateProposal
    lineage: Mapping[str, Any]


@dataclass(frozen=True)
class GateDecision:
    passed: bool
    suite_frozen: bool
    divergence_known: bool
    reason: str = ""

    def __post_init__(self) -> None:
        if not all(isinstance(value, bool) for value in (self.passed, self.suite_frozen, self.divergence_known)):
            raise AutomationError("gate booleans are required")


@dataclass(frozen=True)
class PaceBudgetRequest:
    trigger: AutomationTrigger
    now: datetime
    estimated_cost: float
    weekly_candidate_count: int
    weekly_trigger_count: int
    weekly_spend: float


@dataclass(frozen=True)
class PaceBudgetDecision:
    allowed: bool
    reason: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.allowed, bool):
            raise AutomationError("pacing/budget allowed must be boolean")


@dataclass(frozen=True)
class ExperimentRequest:
    trigger: AutomationTrigger
    job_id: str
    candidate_ids: tuple[str, ...]
    mode: str
    lineage: Mapping[str, Any]


@dataclass(frozen=True)
class ExperimentReceipt:
    experiment_id: str
    tenant_id: str
    env: str
    mode: str = "shadow"

    def __post_init__(self) -> None:
        _required(self.experiment_id, "experiment id")
        _required(self.tenant_id, "experiment tenant_id")
        if self.env not in VALID_ENVS:
            raise AutomationError("experiment env is unsupported")
        if self.mode != "shadow":
            raise AutomationError("automatic experiment mode must be shadow")


@dataclass(frozen=True)
class AutomationResult:
    status: str
    task_id: str
    lineage: Mapping[str, Any]
    candidate_ids: tuple[str, ...] = ()
    experiment_id: str | None = None
    reason: str = ""


@dataclass(frozen=True)
class AutomationReservation:
    """Atomic lease returned by an :class:`AutomationLedger`."""

    granted: bool
    reason: str | None = None
    token: str | None = None
    existing: Mapping[str, Any] | None = None
    weekly_candidate_count: int = 0
    weekly_trigger_count: int = 0
    weekly_spend: float = 0.0
    # Capacity held by this lease before the factory returns a batch.  The
    # default is deliberately conservative (the request's max).
    reserved_candidate_count: int = 0


_VALID_LEDGER_REASONS = frozenset({
    "duplicate", "weekly_trigger_limit", "weekly_candidate_limit",
    "weekly_budget_exhausted", "reservation_expired",
})


def _valid_reservation(value: Any) -> bool:
    if not isinstance(value, AutomationReservation) or not isinstance(value.granted, bool):
        return False
    if value.granted:
        if (not isinstance(value.token, str) or not value.token
                or value.reason not in (None, "") or value.existing is not None):
            return False
    else:
        if value.token is not None or not isinstance(value.reason, str) or value.reason not in _VALID_LEDGER_REASONS:
            return False
        if value.reason == "duplicate":
            if not isinstance(value.existing, Mapping):
                return False
        elif value.existing is not None:
            return False
    try:
        return (isinstance(value.weekly_candidate_count, int)
                and not isinstance(value.weekly_candidate_count, bool)
                and value.weekly_candidate_count >= 0
                and isinstance(value.weekly_trigger_count, int)
                and not isinstance(value.weekly_trigger_count, bool)
                and value.weekly_trigger_count >= 0
                and isinstance(value.reserved_candidate_count, int)
                and not isinstance(value.reserved_candidate_count, bool)
                and value.reserved_candidate_count >= 0
                and isinstance(value.weekly_spend, Real)
                and not isinstance(value.weekly_spend, bool)
                and math.isfinite(float(value.weekly_spend))
                and value.weekly_spend >= 0
                and (not value.granted or value.reserved_candidate_count >= 1))
    except (TypeError, ValueError):
        return False


def _candidate_count(value: Any) -> int:
    """Validate an authoritative completion count without bool coercion."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise AutomationLedgerInvalid("automation authority returned invalid candidate count")
    return value


def _reservation_capacity(*, dedupe_window_seconds: float,
                          max_candidates_per_week: int,
                          max_triggers_per_week: int,
                          weekly_budget: float, estimated_cost: float,
                          max_candidates_per_trigger: int | None) -> int:
    """Validate direct ledger calls identically for both implementations."""
    if (isinstance(dedupe_window_seconds, bool) or not isinstance(dedupe_window_seconds, Real)
            or not math.isfinite(float(dedupe_window_seconds)) or dedupe_window_seconds < 0):
        raise AutomationLedgerUnavailable("automation authority unavailable")
    if (isinstance(max_candidates_per_week, bool) or not isinstance(max_candidates_per_week, int)
            or max_candidates_per_week < 1 or isinstance(max_triggers_per_week, bool)
            or not isinstance(max_triggers_per_week, int) or max_triggers_per_week < 1):
        raise AutomationLedgerUnavailable("automation authority unavailable")
    for value in (weekly_budget, estimated_cost):
        if (isinstance(value, bool) or not isinstance(value, Real)
                or not math.isfinite(float(value)) or value < 0):
            raise AutomationLedgerUnavailable("automation authority unavailable")
    reserved = max_candidates_per_trigger if max_candidates_per_trigger is not None else max_candidates_per_week
    if (isinstance(reserved, bool) or not isinstance(reserved, int)
            or reserved < 1 or reserved > max_candidates_per_week):
        raise AutomationLedgerUnavailable("automation authority unavailable")
    return reserved


class CandidateFactory(Protocol):
    def __call__(self, request: CandidateRequest) -> Any: ...


class GatePort(Protocol):
    def __call__(self, request: GateRequest) -> Any: ...


class PaceBudgetPort(Protocol):
    def __call__(self, request: PaceBudgetRequest) -> Any: ...


class ExperimentPort(Protocol):
    def __call__(self, request: ExperimentRequest) -> Any: ...


async def _call(port: Any, request: Any, method_names: tuple[str, ...]) -> Any:
    target = port if callable(port) else None
    if target is None:
        for name in method_names:
            candidate = getattr(port, name, None)
            if callable(candidate):
                target = candidate
                break
    if target is None:
        raise AdapterAutomationError("adapter port is not callable")
    try:
        result = target(request)
        return await result if inspect.isawaitable(result) else result
    except Exception as exc:
        raise AdapterAutomationError("adapter port failed") from exc


def _candidate_batch(value: Any, *, expected_scope: tuple[str, str, str, str]) -> CandidateBatch:
    if isinstance(value, CandidateBatch):
        if value.scope != expected_scope:
            raise AdapterAutomationError("candidate factory output is invalid")
        return value
    if isinstance(value, Mapping):
        job_id = value.get("job_id")
        candidates = value.get("candidates")
        scope = value.get("scope")
    else:
        job_id = getattr(value, "job_id", None)
        candidates = getattr(value, "candidates", None)
        scope = getattr(value, "scope", None)
    if not isinstance(candidates, Sequence) or isinstance(candidates, (str, bytes)):
        raise AdapterAutomationError("candidate factory output is invalid")
    try:
        normalized: list[CandidateProposal] = []
        for item in candidates:
            if isinstance(item, CandidateProposal):
                normalized.append(item)
            elif isinstance(item, Mapping):
                normalized.append(CandidateProposal(
                    candidate_id=item.get("candidate_id", item.get("id", "")),
                    payload=item.get("payload", {})))
            else:
                normalized.append(CandidateProposal(
                    candidate_id=getattr(item, "candidate_id", ""),
                    payload=getattr(item, "payload", {})))
        batch = CandidateBatch(job_id=job_id, candidates=tuple(normalized), scope=tuple(scope))
        if batch.scope != expected_scope:
            raise AutomationError("candidate batch scope does not match trigger")
        return batch
    except (AutomationError, TypeError) as exc:
        raise AdapterAutomationError("candidate factory output is invalid") from exc


def _gate_decision(value: Any) -> GateDecision:
    if isinstance(value, GateDecision):
        return value
    if not isinstance(value, Mapping):
        raise AdapterAutomationError("gate output is invalid")
    try:
        return GateDecision(
            passed=value["passed"], suite_frozen=value["suite_frozen"],
            divergence_known=value["divergence_known"], reason=str(value.get("reason", "")))
    except (KeyError, AutomationError) as exc:
        raise AdapterAutomationError("gate output is invalid") from exc


def _pace_decision(value: Any) -> PaceBudgetDecision:
    if isinstance(value, PaceBudgetDecision):
        return value
    if isinstance(value, bool):
        return PaceBudgetDecision(value)
    if isinstance(value, Mapping) and isinstance(value.get("allowed"), bool):
        return PaceBudgetDecision(value["allowed"], str(value.get("reason", "")))
    raise AdapterAutomationError("pacing/budget output is invalid")


def _experiment_receipt(value: Any, *, trigger: AutomationTrigger) -> ExperimentReceipt:
    if isinstance(value, ExperimentReceipt):
        receipt = value
    elif isinstance(value, Mapping):
        receipt = ExperimentReceipt(
            value.get("experiment_id", ""), value.get("tenant_id", ""),
            value.get("env", ""), value.get("mode", ""))
    else:
        receipt = ExperimentReceipt(
            getattr(value, "experiment_id", ""), getattr(value, "tenant_id", ""),
            getattr(value, "env", ""), getattr(value, "mode", ""))
    if (receipt.tenant_id, receipt.env) != (trigger.tenant_id, trigger.env):
        raise AdapterAutomationError("experiment receipt scope mismatch")
    return receipt


def _ledger_scope(trigger: AutomationTrigger) -> tuple[str, str, str, str, str]:
    # Keep every scope component in the authority identity.  The Redis
    # implementation hashes this tuple before constructing a key.
    return (trigger.tenant_id, trigger.env, trigger.source,
            trigger.version, trigger.trigger)


def _ledger_budget_scope(trigger: AutomationTrigger) -> tuple[str, str, str, str]:
    """Weekly quota identity; all automation trigger kinds share this pool."""
    return (trigger.tenant_id, trigger.env, trigger.source, trigger.version)


def _week_id(now: datetime) -> str:
    iso = _utc(now).isocalendar()
    return f"{iso.year}-{int(iso.week)}"


def _result_snapshot(result: AutomationResult) -> dict[str, Any]:
    """Small, stable replay record; adapter payloads never enter the ledger."""
    return {
        "status": result.status,
        "task_ref": _digest(result.task_id),
        "candidate_count": len(result.candidate_ids),
        "evidence_ref": _digest({
            "job": result.lineage.get("optimization_job", {}).get("job_id"),
            "candidates": result.candidate_ids,
            "experiment": result.experiment_id,
        }),
        "reason": result.reason if result.reason in {
            "", "auto experiment creation is disabled", "production requires independent review",
            "suite_frozen", "divergence_unknown", "gate_failed", "pacing_denied",
            "weekly candidate limit reached", "candidate_adapter_error", "gate_adapter_error",
            "experiment_adapter_error", "trigger is inside dedupe window",
        } else "automation_failed",
    }


def _snapshot_result(trigger: AutomationTrigger, value: Mapping[str, Any]) -> AutomationResult:
    """Return a safe duplicate receipt without trusting authority fields."""
    status = value.get("status")
    if not isinstance(status, str) or status not in {
        "in_progress", "candidate_created", "experiment_created", "gate_denied",
        "human_review_required", "failed", "budget_denied", "duplicate",
    }:
        raise AutomationError("automation authority returned an invalid snapshot")
    reason = value.get("reason", "trigger is inside dedupe window")
    if not isinstance(reason, str) or reason not in {
        "", "auto experiment creation is disabled", "production requires independent review",
        "suite_frozen", "divergence_unknown", "gate_failed", "pacing_denied",
        "weekly candidate limit reached", "candidate_adapter_error", "gate_adapter_error",
        "experiment_adapter_error", "trigger is inside dedupe window",
    }:
        reason = "trigger is inside dedupe window"
    evidence_ref = value.get("evidence_ref", "")
    if not isinstance(evidence_ref, str) or re.fullmatch(r"[0-9a-f]{64}", evidence_ref) is None:
        evidence_ref = ""
    return AutomationResult(
        status="duplicate", task_id=trigger.event_id,
        lineage={"trigger": trigger.lineage(),
                 "evidence": {"reference": evidence_ref}},
        reason=reason or "trigger is inside dedupe window")


class AutomationLedger(Protocol):
    async def lookup(self, *, trigger: AutomationTrigger, now: datetime,
                     dedupe_window_seconds: float) -> Mapping[str, Any] | None: ...

    async def usage(self, *, trigger: AutomationTrigger, now: datetime) -> Mapping[str, Any]: ...

    async def reserve(self, *, trigger: AutomationTrigger, now: datetime,
                      dedupe_window_seconds: float, max_candidates_per_week: int,
                      max_triggers_per_week: int, weekly_budget: float,
                      estimated_cost: float,
                      max_candidates_per_trigger: int | None = None) -> AutomationReservation: ...

    async def finalize(self, *, token: str, result: AutomationResult,
                       now: datetime, dedupe_window_seconds: float,
                       candidate_count: int) -> None: ...


class InMemoryAutomationLedger:
    """Default compatibility ledger; share one instance across service restarts."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._dedupe: dict[tuple[str, str, str, str, str], tuple[datetime, str, dict[str, Any]]] = {}
        self._usage: dict[tuple[tuple[str, str, str, str], str], dict[str, float]] = {}
        self._reservations: dict[str, tuple[tuple[str, str, str, str], str, datetime, float, int, tuple[str, str, str, str, str]]] = {}

    @staticmethod
    def _key(trigger: AutomationTrigger) -> tuple[str, str, str, str, str]:
        return _ledger_scope(trigger)

    def _counter(self, trigger: AutomationTrigger, now: datetime) -> dict[str, float]:
        key = (_ledger_budget_scope(trigger), _week_id(now))
        return self._usage.setdefault(key, {"candidates": 0.0, "triggers": 0.0, "spend": 0.0})

    async def lookup(self, *, trigger: AutomationTrigger, now: datetime,
                     dedupe_window_seconds: float) -> Mapping[str, Any] | None:
        del dedupe_window_seconds
        now = _utc(now)
        async with self._lock:
            found = self._dedupe.get(self._key(trigger))
            if found is None:
                return None
            expires, _token, snapshot = found
            if expires <= now:
                self._dedupe.pop(self._key(trigger), None)
                return None
            return dict(snapshot)

    async def usage(self, *, trigger: AutomationTrigger, now: datetime) -> Mapping[str, Any]:
        async with self._lock:
            counter = self._counter(trigger, _utc(now))
            return {"candidates": int(counter["candidates"]),
                    "triggers": int(counter["triggers"]),
                    "spend": float(counter["spend"])}

    async def reserve(self, *, trigger: AutomationTrigger, now: datetime,
                      dedupe_window_seconds: float, max_candidates_per_week: int,
                      max_triggers_per_week: int, weekly_budget: float,
                      estimated_cost: float,
                      max_candidates_per_trigger: int | None = None) -> AutomationReservation:
        now = _utc(now)
        reserved_candidates = _reservation_capacity(
            dedupe_window_seconds=dedupe_window_seconds,
            max_candidates_per_week=max_candidates_per_week,
            max_triggers_per_week=max_triggers_per_week, weekly_budget=weekly_budget,
            estimated_cost=estimated_cost,
            max_candidates_per_trigger=max_candidates_per_trigger)
        async with self._lock:
            key = self._key(trigger)
            found = self._dedupe.get(key)
            if found is not None:
                expires, _token, snapshot = found
                if expires > now:
                    return AutomationReservation(False, "duplicate", existing=dict(snapshot))
                self._dedupe.pop(key, None)
            for stale_token, stale in list(self._reservations.items()):
                if stale[2] <= now:
                    self._reservations.pop(stale_token, None)
            counter = self._counter(trigger, now)
            budget_key = _ledger_budget_scope(trigger)
            pending = [item for item in self._reservations.values()
                       if item[0] == budget_key and item[1] == _week_id(now)
                       and item[2] > now]
            pending_triggers = len(pending)
            pending_candidates = sum(item[4] for item in pending)
            pending_spend = sum(item[3] for item in pending)
            if counter["triggers"] + pending_triggers >= max_triggers_per_week:
                return AutomationReservation(False, "weekly_trigger_limit",
                                              weekly_candidate_count=int(counter["candidates"]),
                                              weekly_trigger_count=int(counter["triggers"]),
                                              weekly_spend=counter["spend"])
            if counter["spend"] + pending_spend + estimated_cost > weekly_budget:
                return AutomationReservation(False, "weekly_budget_exhausted",
                                              weekly_candidate_count=int(counter["candidates"]),
                                              weekly_trigger_count=int(counter["triggers"]),
                                              weekly_spend=counter["spend"])
            if counter["candidates"] + pending_candidates + reserved_candidates > max_candidates_per_week:
                return AutomationReservation(False, "weekly_candidate_limit",
                                              weekly_candidate_count=int(counter["candidates"]),
                                              weekly_trigger_count=int(counter["triggers"]),
                                              weekly_spend=counter["spend"])
            token = uuid.uuid4().hex
            lease_expiry = now + timedelta(seconds=max(86400.0, float(dedupe_window_seconds) + 3600.0))
            # A zero window disables post-completion replay, not single-flight
            # protection while the factory is running.
            dedupe_expiry = (now + timedelta(seconds=float(dedupe_window_seconds))
                             if dedupe_window_seconds > 0 else lease_expiry)
            self._reservations[token] = (_ledger_budget_scope(trigger), _week_id(now),
                                         lease_expiry, estimated_cost, reserved_candidates, key)
            self._dedupe[key] = (dedupe_expiry, token, {"status": "in_progress", "task_ref": _digest(trigger.event_id)})
            return AutomationReservation(True, token=token,
                                         weekly_candidate_count=int(counter["candidates"]),
                                         weekly_trigger_count=int(counter["triggers"]),
                                         weekly_spend=counter["spend"],
                                         reserved_candidate_count=reserved_candidates)

    async def finalize(self, *, token: str, result: AutomationResult,
                       now: datetime, dedupe_window_seconds: float,
                       candidate_count: int) -> None:
        candidate_count = _candidate_count(candidate_count)
        now = _utc(now)
        async with self._lock:
            reservation = self._reservations.pop(token, None)
            if reservation is None:
                return
            budget_key, week, lease_expiry, estimated_cost, reserved_candidates, dedupe_key = reservation
            if lease_expiry <= now:
                return
            counter = self._usage.setdefault((budget_key, week), {"candidates": 0.0, "triggers": 0.0, "spend": 0.0})
            counter["candidates"] += candidate_count
            counter["triggers"] += 1
            counter["spend"] += estimated_cost
            found = self._dedupe.get(dedupe_key)
            if found is not None and found[1] == token and dedupe_window_seconds <= 0:
                self._dedupe.pop(dedupe_key, None)
            elif found is not None and found[1] == token and found[0] > now:
                self._dedupe[dedupe_key] = (found[0], token, _result_snapshot(result))


class RedisAutomationLedger:
    """Redis/Lua authority for cross-process candidate and experiment leases."""

    _RESERVE_LUA = """
local existing = redis.call('GET', KEYS[1])
if existing then return {2, existing} end
local max_candidates = tonumber(ARGV[1])
local max_triggers = tonumber(ARGV[2])
local budget = tonumber(ARGV[3])
local estimated = tonumber(ARGV[4])
if not max_candidates or not max_triggers or not budget or not estimated
   or max_candidates < 1 or max_candidates ~= math.floor(max_candidates)
   or max_triggers < 1 or max_triggers ~= math.floor(max_triggers)
   or budget < 0 or estimated < 0 then return {-1, 'invalid'} end
local triggers = tonumber(redis.call('HGET', KEYS[2], 'triggers') or '0')
local candidates = tonumber(redis.call('HGET', KEYS[2], 'candidates') or '0')
local spend = tonumber(redis.call('HGET', KEYS[2], 'spend') or '0')
local pending_triggers = 0
local pending_spend = 0
local pending_candidates = 0
redis.call('ZREMRANGEBYSCORE', KEYS[4], '-inf', ARGV[7])
for _, token in ipairs(redis.call('ZRANGE', KEYS[4], 0, -1)) do
  local record = redis.call('HGET', KEYS[3], token)
  if record then
    local split = string.find(record, '|', 1, true)
    if not split then return {-1, 'invalid'} end
    local cost = tonumber(string.sub(record, 1, split - 1))
    local reserved = tonumber(string.sub(record, split + 1))
    if not cost or not reserved or cost < 0 or reserved < 1 or reserved ~= math.floor(reserved) then
      return {-1, 'invalid'}
    end
    pending_triggers = pending_triggers + 1
    pending_spend = pending_spend + cost
    pending_candidates = pending_candidates + reserved
  end
end
if triggers + pending_triggers >= max_triggers then return {0, 'weekly_trigger_limit'} end
if spend + pending_spend + estimated > budget then return {0, 'weekly_budget_exhausted'} end
local reserved_candidates = tonumber(ARGV[10])
if not reserved_candidates or reserved_candidates < 1 or reserved_candidates ~= math.floor(reserved_candidates)
   or candidates + pending_candidates + reserved_candidates > max_candidates then
  return {0, 'weekly_candidate_limit'}
end
local token = ARGV[5]
redis.call('HSET', KEYS[3], token, tostring(estimated) .. '|' .. tostring(reserved_candidates))
redis.call('PEXPIRE', KEYS[3], ARGV[6])
redis.call('ZADD', KEYS[4], ARGV[7] + ARGV[6], token)
redis.call('HSET', KEYS[2], 'candidates', candidates, 'triggers', triggers, 'spend', spend)
redis.call('PEXPIRE', KEYS[2], ARGV[11])
redis.call('PSETEX', KEYS[1], ARGV[8], ARGV[9])
return {1, token, candidates, triggers, spend, reserved_candidates}
"""
    _FINALIZE_LUA = """
local record = redis.call('HGET', KEYS[3], ARGV[1])
if not record then return 0 end
local expiry = redis.call('ZSCORE', KEYS[4], ARGV[1])
if not expiry or tonumber(expiry) <= tonumber(ARGV[3]) then
  redis.call('HDEL', KEYS[3], ARGV[1]); redis.call('ZREM', KEYS[4], ARGV[1]); return 0
end
local split = string.find(record, '|')
if not split then return -999 end
local cost = tonumber(string.sub(record, 1, split - 1))
local completed = tonumber(ARGV[2])
if not cost or cost < 0 or not completed or completed < 0 or completed ~= math.floor(completed) then return -999 end
local remaining = redis.call('PTTL', KEYS[1])
-- A live marker without an expiry is malformed.  Do not consume the pending
-- reservation, because a caller cannot safely know whether accounting ran.
if remaining == -1 then return -999 end
redis.call('HDEL', KEYS[3], ARGV[1]); redis.call('ZREM', KEYS[4], ARGV[1])
redis.call('HINCRBY', KEYS[2], 'candidates', completed)
redis.call('HINCRBY', KEYS[2], 'triggers', 1)
redis.call('HINCRBYFLOAT', KEYS[2], 'spend', tonumber(cost))
if ARGV[5] == '0' then
  redis.call('DEL', KEYS[1])
elseif remaining > 0 then
  redis.call('PSETEX', KEYS[1], remaining, ARGV[4])
end
return remaining
"""

    def __init__(self, redis_client: Any | None = None, *, key_prefix: str = "continuous-automation:v1") -> None:
        if redis_client is None:
            try:
                from thor_platform import redis_client as infra_redis
                redis_client = infra_redis.redis_client
            except Exception as exc:  # pragma: no cover
                raise AutomationLedgerUnavailable("automation authority unavailable") from exc
        self.redis = redis_client
        self.key_prefix = _required(key_prefix, "key_prefix")
        self._tokens: dict[str, tuple[tuple[str, str, str, str], int]] = {}

    @staticmethod
    def _decode(value: Any) -> str:
        return value.decode() if isinstance(value, bytes) else str(value)

    def _keys(self, trigger: AutomationTrigger, now: datetime | None = None) -> tuple[str, str, str, str]:
        now = _utc(now)
        # Scope identity is hashed without redaction: redacting a source name
        # before hashing would make distinct source/version scopes collide.
        def scope_hash(*parts: Any) -> str:
            return hashlib.sha256(json.dumps(parts, sort_keys=True,
                                             separators=(",", ":"), default=str).encode()).hexdigest()
        scope = scope_hash(self.key_prefix, "scope", *_ledger_scope(trigger))
        budget_scope = _ledger_budget_scope(trigger)
        week = scope_hash(self.key_prefix, "week", *budget_scope, _week_id(now))
        reservation = scope_hash(self.key_prefix, "reservations", *budget_scope, _week_id(now))
        pending = scope_hash(self.key_prefix, "pending", *budget_scope, _week_id(now))
        return (f"{self.key_prefix}:d:{scope}", f"{self.key_prefix}:u:{week}",
                f"{self.key_prefix}:r:{reservation}", f"{self.key_prefix}:p:{pending}")

    async def lookup(self, *, trigger: AutomationTrigger, now: datetime,
                     dedupe_window_seconds: float) -> Mapping[str, Any] | None:
        del dedupe_window_seconds
        try:
            value = await self.redis.get(self._keys(trigger, _utc(now))[0])
        except Exception as exc:
            raise AutomationLedgerUnavailable("automation authority unavailable") from exc
        if value is None:
            return None
        try:
            decoded = json.loads(self._decode(value))
            if not isinstance(decoded, Mapping):
                raise ValueError
            return dict(decoded)
        except (TypeError, ValueError) as exc:
            raise AutomationLedgerUnavailable("automation authority unavailable") from exc

    async def usage(self, *, trigger: AutomationTrigger, now: datetime) -> Mapping[str, Any]:
        # Tiny test doubles and some Redis protocol facades expose only GET
        # and EVAL.  The reservation Lua remains authoritative in that case;
        # returning a preflight zero only avoids requiring a hash read before
        # the atomic operation.
        if not callable(getattr(self.redis, "hgetall", None)):
            return {"candidates": 0, "triggers": 0, "spend": 0.0}
        try:
            values = await self.redis.hgetall(self._keys(trigger, _utc(now))[1])
        except Exception as exc:
            raise AutomationLedgerUnavailable("automation authority unavailable") from exc
        try:
            def get(name: str, default: str) -> str:
                value = values.get(name, values.get(name.encode(), default))
                return self._decode(value) if value is not None else default
            candidates = int(get("candidates", "0"))
            triggers = int(get("triggers", "0"))
            spend = float(get("spend", "0"))
            if candidates < 0 or triggers < 0 or not math.isfinite(spend) or spend < 0:
                raise ValueError
            return {"candidates": candidates,
                    "triggers": triggers,
                    "spend": spend}
        except (TypeError, ValueError, AttributeError) as exc:
            raise AutomationLedgerInvalid("automation authority returned invalid usage") from exc

    async def reserve(self, *, trigger: AutomationTrigger, now: datetime,
                      dedupe_window_seconds: float, max_candidates_per_week: int,
                      max_triggers_per_week: int, weekly_budget: float,
                      estimated_cost: float,
                      max_candidates_per_trigger: int | None = None) -> AutomationReservation:
        now = _utc(now)
        reserved_candidates = _reservation_capacity(
            dedupe_window_seconds=dedupe_window_seconds,
            max_candidates_per_week=max_candidates_per_week,
            max_triggers_per_week=max_triggers_per_week, weekly_budget=weekly_budget,
            estimated_cost=estimated_cost,
            max_candidates_per_trigger=max_candidates_per_trigger)
        dedupe_ms = max(0, int(float(dedupe_window_seconds) * 1000))
        # Reservation lease is independent from the user-facing dedupe TTL;
        # a long-running factory still commits usage after dedupe expires.
        lease_ms = max(24 * 60 * 60 * 1000, dedupe_ms + 60 * 60 * 1000)
        # A zero post-completion window still needs a live in-flight marker.
        initial_dedupe_ms = dedupe_ms or lease_ms
        usage_ttl_ms = max(7 * 24 * 60 * 60 * 1000 + 60_000, lease_ms)
        token = uuid.uuid4().hex
        keys = self._keys(trigger, now)
        initial = json.dumps({"status": "in_progress", "task_ref": _digest(trigger.event_id)}, separators=(",", ":"))
        try:
            raw = await self.redis.eval(self._RESERVE_LUA, 4, *keys,
                                        max_candidates_per_week, max_triggers_per_week,
                                        weekly_budget, estimated_cost, token, lease_ms,
                                        int(now.timestamp() * 1000), initial_dedupe_ms, initial,
                                        reserved_candidates, usage_ttl_ms)
            code = int(raw[0])
            detail = self._decode(raw[1]) if len(raw) > 1 else ""
        except AutomationLedgerInvalid:
            raise
        except Exception as exc:
            raise AutomationLedgerUnavailable("automation authority unavailable") from exc
        if code == 2:
            try:
                existing = json.loads(detail)
                if not isinstance(existing, Mapping):
                    raise ValueError
            except (TypeError, ValueError) as exc:
                raise AutomationLedgerUnavailable("automation authority unavailable") from exc
            return AutomationReservation(False, "duplicate", existing=dict(existing))
        if code == 0 and detail in _VALID_LEDGER_REASONS:
            return AutomationReservation(False, detail)
        if code != 1 or not detail:
            raise AutomationLedgerUnavailable("automation authority unavailable")
        self._tokens[detail] = (keys, dedupe_ms if dedupe_window_seconds > 0 else 0)
        try:
            current = {
                "candidates": int(raw[2]) if len(raw) > 2 else 0,
                "triggers": int(raw[3]) if len(raw) > 3 else 0,
                "spend": float(raw[4]) if len(raw) > 4 else 0.0,
            }
            if (current["candidates"] < 0 or current["triggers"] < 0
                    or not math.isfinite(current["spend"]) or current["spend"] < 0):
                raise ValueError
        except (TypeError, ValueError, IndexError) as exc:
            raise AutomationLedgerUnavailable("automation authority unavailable") from exc
        return AutomationReservation(True, token=detail,
                                     weekly_candidate_count=int(current["candidates"]),
                                     weekly_trigger_count=int(current["triggers"]),
                                     weekly_spend=float(current["spend"]),
                                     reserved_candidate_count=reserved_candidates)

    async def finalize(self, *, token: str, result: AutomationResult,
                       now: datetime, dedupe_window_seconds: float,
                       candidate_count: int) -> None:
        del dedupe_window_seconds
        candidate_count = _candidate_count(candidate_count)
        lease = self._tokens.get(token)
        if lease is None:
            return
        keys, dedupe_ms = lease
        try:
            outcome = await self.redis.eval(self._FINALIZE_LUA, 4, *keys, token,
                                  candidate_count,
                                  int(_utc(now).timestamp() * 1000),
                                  json.dumps(_result_snapshot(result), separators=(",", ":")),
                                  str(dedupe_ms))
        except Exception as exc:
            raise AutomationLedgerUnavailable("automation authority unavailable") from exc
        # Redis PTTL uses -2 to mean the dedupe key expired/deleted.  That is
        # valid: usage is still committed, but a late finalize must not revive
        # the snapshot.  Negative sentinels below -2 leave pending untouched.
        if int(outcome) < -2:
            raise AutomationLedgerInvalid("automation authority returned malformed reservation")
        self._tokens.pop(token, None)


class ContinuousAutomation:
    """Bounded orchestration for automatic candidate and experiment paths."""

    def __init__(
        self, *, candidate_factory: CandidateFactory, gate: GatePort,
        pacing_budget: PaceBudgetPort, experiment_service: ExperimentPort,
        candidate_enabled: bool = AUTO_CANDIDATE_ENABLED,
        experiment_enabled: bool = AUTO_EXPERIMENT_ENABLED,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        dedupe_window_seconds: float = 3600,
        max_candidates_per_week: int = 20,
        max_candidates_per_trigger: int | None = None,
        max_triggers_per_week: int = 10,
        weekly_budget: float = 100.0,
        automation_ledger: AutomationLedger | None = None,
        ledger: AutomationLedger | None = None,
    ) -> None:
        for port, name in ((candidate_factory, "candidate_factory"), (gate, "gate"),
                           (pacing_budget, "pacing_budget"), (experiment_service, "experiment_service")):
            if not callable(port) and not any(callable(getattr(port, method, None))
                                              for method in ("create", "build", "create_job", "create_candidates",
                                                             "create_experiment", "evaluate", "check", "allow",
                                                             "authorize", "run")):
                raise AutomationError(f"{name} port is required")
        if (isinstance(dedupe_window_seconds, bool) or not isinstance(dedupe_window_seconds, Real)
                or not math.isfinite(float(dedupe_window_seconds)) or dedupe_window_seconds < 0):
            raise AutomationError("dedupe window must be non-negative")
        if (isinstance(max_candidates_per_week, bool) or not isinstance(max_candidates_per_week, int)
                or max_candidates_per_week < 1):
            raise AutomationError("max_candidates_per_week must be positive")
        if max_candidates_per_trigger is not None and (
                isinstance(max_candidates_per_trigger, bool)
                or not isinstance(max_candidates_per_trigger, int)
                or max_candidates_per_trigger < 1
                or max_candidates_per_trigger > max_candidates_per_week):
            raise AutomationError("max_candidates_per_trigger must be within weekly limit")
        if (isinstance(max_triggers_per_week, bool) or not isinstance(max_triggers_per_week, int)
                or max_triggers_per_week < 1):
            raise AutomationError("max_triggers_per_week must be positive")
        self.candidate_factory = candidate_factory
        self.gate = gate
        self.pacing_budget = pacing_budget
        self.experiment_service = experiment_service
        self.candidate_enabled = bool(candidate_enabled)
        self.experiment_enabled = bool(experiment_enabled)
        self.clock = clock
        self.dedupe_window_seconds = float(dedupe_window_seconds)
        self.max_candidates_per_week = max_candidates_per_week
        self.max_candidates_per_trigger = max_candidates_per_trigger or max_candidates_per_week
        self.max_triggers_per_week = max_triggers_per_week
        self.weekly_budget = _finite(weekly_budget, "weekly_budget")
        if automation_ledger is not None and ledger is not None and automation_ledger is not ledger:
            raise AutomationError("only one automation ledger may be supplied")
        self.automation_ledger: AutomationLedger = (
            automation_ledger or ledger or InMemoryAutomationLedger())
        for name in ("lookup", "reserve", "finalize"):
            if not callable(getattr(self.automation_ledger, name, None)):
                raise AutomationError("automation ledger is incomplete")
        self._weekly: dict[tuple[str, str, str, str, str], dict[str, float]] = {}
        self._tasks: dict[tuple[str, str, str], AutomationResult] = {}

    def _now(self) -> datetime:
        return _utc(self.clock())

    @staticmethod
    def _week(now: datetime) -> tuple[str, int]:
        iso = now.isocalendar()
        return str(iso.year), int(iso.week)

    def _counter(self, trigger: AutomationTrigger, now: datetime) -> dict[str, float]:
        key = (
            trigger.tenant_id, trigger.env, trigger.source, trigger.version,
            f"{self._week(now)[0]}-{self._week(now)[1]}")
        return self._weekly.setdefault(key, {"candidates": 0.0, "triggers": 0.0, "spend": 0.0})

    def _result(self, trigger: AutomationTrigger, status: str, *, reason: str = "",
                job_id: str | None = None, candidate_ids: tuple[str, ...] = (),
                experiment_id: str | None = None, experiment_mode: str = "shadow",
                gate: Any = None) -> AutomationResult:
        lineage: dict[str, Any] = {"trigger": trigger.lineage()}
        if job_id is not None:
            lineage["optimization_job"] = {"job_id": job_id}
        if candidate_ids:
            lineage["candidates"] = [{"candidate_id": item} for item in candidate_ids]
        if gate is not None:
            lineage["gate"] = _safe(gate)
        if experiment_id is not None:
            lineage["experiment"] = {
                "experiment_id": experiment_id, "env": trigger.env,
                "mode": experiment_mode,
            }
        return AutomationResult(
            status=status, task_id=trigger.event_id, lineage=lineage,
            candidate_ids=candidate_ids, experiment_id=experiment_id, reason=reason)

    async def _finalize_ledger(self, token: str | None, result: AutomationResult,
                               now: datetime, candidate_count: int) -> None:
        if token is None:
            return
        try:
            await self.automation_ledger.finalize(
                token=token, result=result, now=now,
                dedupe_window_seconds=self.dedupe_window_seconds,
                candidate_count=candidate_count)
        except Exception:
            # A granted lease remains authoritative until TTL expiry.  Never
            # retry adapters merely because the completion write was lost.
            return

    async def _usage(self, trigger: AutomationTrigger, now: datetime) -> dict[str, float]:
        usage = getattr(self.automation_ledger, "usage", None)
        if not callable(usage):
            return self._counter(trigger, now)
        try:
            value = await usage(trigger=trigger, now=now)
            if not isinstance(value, Mapping):
                raise ValueError
            candidates = value.get("candidates", 0)
            triggers = value.get("triggers", 0)
            spend = value.get("spend", 0)
            if (isinstance(candidates, bool) or not isinstance(candidates, int)
                    or candidates < 0 or isinstance(triggers, bool)
                    or not isinstance(triggers, int) or triggers < 0
                    or isinstance(spend, bool) or not isinstance(spend, Real)
                    or not math.isfinite(float(spend)) or spend < 0):
                raise AutomationLedgerInvalid("automation authority returned invalid usage")
            return {"candidates": candidates, "triggers": triggers,
                    "spend": float(spend)}
        except AutomationLedgerInvalid:
            raise
        except Exception as exc:
            raise AutomationLedgerUnavailable("automation authority unavailable") from exc

    async def handle(self, trigger: AutomationTrigger) -> AutomationResult:
        if not isinstance(trigger, AutomationTrigger):
            raise AutomationError("trigger must be AutomationTrigger")
        task_key = (trigger.tenant_id, trigger.env, trigger.event_id)
        prior = self._tasks.get(task_key)
        if prior is not None:
            prior_trigger = prior.lineage.get("trigger", {})
            if (prior_trigger.get("source"), prior_trigger.get("version"), prior_trigger.get("trigger")) != (
                    trigger.source, trigger.version, trigger.trigger):
                raise AutomationError("event_id cannot be reused for another trigger scope")
            return prior
        if not self.candidate_enabled:
            return self._result(trigger, "disabled", reason="auto candidate creation is disabled")
        now = self._now()
        try:
            prior_value = await self.automation_ledger.lookup(
                trigger=trigger, now=now,
                dedupe_window_seconds=self.dedupe_window_seconds)
        except Exception:
            return self._result(trigger, "failed", reason="automation_authority_unavailable")
        if prior_value is not None:
            if not isinstance(prior_value, Mapping):
                return self._result(trigger, "failed", reason="automation_authority_invalid")
            try:
                duplicate = _snapshot_result(trigger, prior_value)
            except AutomationError:
                return self._result(trigger, "failed", reason="automation_authority_invalid")
            self._tasks[task_key] = duplicate
            return duplicate
        try:
            counter = await self._usage(trigger, now)
        except AutomationLedgerInvalid:
            return self._result(trigger, "failed", reason="automation_authority_invalid")
        except AutomationLedgerUnavailable:
            return self._result(trigger, "failed", reason="automation_authority_unavailable")
        estimated_cost = _finite(trigger.metadata.get("estimated_cost", 0), "estimated_cost")
        if counter["triggers"] >= self.max_triggers_per_week:
            return self._result(trigger, "budget_denied", reason="weekly trigger limit reached")
        if counter["spend"] + estimated_cost > self.weekly_budget:
            return self._result(trigger, "budget_denied", reason="weekly budget exhausted")
        pace_request = PaceBudgetRequest(
            trigger=trigger, now=now, estimated_cost=estimated_cost,
            weekly_candidate_count=int(counter["candidates"]),
            weekly_trigger_count=int(counter["triggers"]), weekly_spend=counter["spend"])
        try:
            pacing = _pace_decision(await _call(
                self.pacing_budget, pace_request, ("check", "allow", "authorize")))
        except AdapterAutomationError:
            return self._result(trigger, "failed", reason="pacing_adapter_error")
        if not pacing.allowed:
            return self._result(trigger, "budget_denied", reason="pacing_denied")
        try:
            reservation = await self.automation_ledger.reserve(
                trigger=trigger, now=now,
                dedupe_window_seconds=self.dedupe_window_seconds,
                max_candidates_per_week=self.max_candidates_per_week,
                max_triggers_per_week=self.max_triggers_per_week,
                weekly_budget=self.weekly_budget,
                estimated_cost=estimated_cost,
                max_candidates_per_trigger=self.max_candidates_per_trigger)
        except Exception:
            return self._result(trigger, "failed", reason="automation_authority_unavailable")
        if not _valid_reservation(reservation):
            return self._result(trigger, "failed", reason="automation_authority_invalid")
        if not reservation.granted:
            if reservation.reason == "duplicate" and reservation.existing is not None:
                try:
                    duplicate = _snapshot_result(trigger, reservation.existing)
                except AutomationError:
                    return self._result(trigger, "failed", reason="automation_authority_invalid")
                self._tasks[task_key] = duplicate
                return duplicate
            reasons = {
                "weekly_trigger_limit": "weekly trigger limit reached",
                "weekly_budget_exhausted": "weekly budget exhausted",
                "weekly_candidate_limit": "weekly candidate limit reached",
            }
            return self._result(trigger, "budget_denied",
                               reason=reasons.get(reservation.reason, "automation_budget_denied"))
        lease_token = reservation.token
        lineage = {"trigger": trigger.lineage()}
        try:
            batch = _candidate_batch(await _call(
                self.candidate_factory,
                CandidateRequest(trigger, lineage, self.max_candidates_per_trigger),
                ("create", "build", "create_job", "create_candidates")),
                expected_scope=(trigger.tenant_id, trigger.env, trigger.source, trigger.version))
        except AdapterAutomationError:
            result = self._result(trigger, "failed", reason="candidate_adapter_error")
            # The factory may have created an unparseable batch.  Charge the
            # full conservative reservation rather than releasing it as zero.
            await self._finalize_ledger(lease_token, result, now,
                                        reservation.reserved_candidate_count)
            self._tasks[task_key] = result
            return result
        if (len(batch.candidates) > reservation.reserved_candidate_count
                or len(batch.candidates) > self.max_candidates_per_trigger
                or reservation.weekly_candidate_count + len(batch.candidates) > self.max_candidates_per_week):
            result = self._result(trigger, "failed", reason="candidate_adapter_error",
                                  job_id=batch.job_id,
                                  candidate_ids=tuple(item.candidate_id for item in batch.candidates))
            # The invalid factory output already exists externally; count the
            # actual batch conservatively so it cannot escape weekly usage.
            await self._finalize_ledger(lease_token, result, now, len(batch.candidates))
            self._tasks[task_key] = result
            return result
        candidate_ids = tuple(item.candidate_id for item in batch.candidates)
        gate_values: list[dict[str, Any]] = []
        try:
            for candidate in batch.candidates:
                decision = _gate_decision(await _call(
                    self.gate, GateRequest(trigger, batch.job_id, candidate, lineage), ("evaluate", "check", "run")))
                gate_values.append({"candidate_id": candidate.candidate_id, "passed": decision.passed,
                                    "suite_frozen": decision.suite_frozen,
                                    "divergence_known": decision.divergence_known})
                if decision.suite_frozen:
                    result = self._result(trigger, "gate_denied", reason="suite_frozen",
                                          job_id=batch.job_id, candidate_ids=candidate_ids, gate=gate_values)
                    await self._finalize_ledger(lease_token, result, now, len(candidate_ids))
                    self._tasks[task_key] = result
                    return result
                if not decision.divergence_known:
                    result = self._result(trigger, "gate_denied", reason="divergence_unknown",
                                          job_id=batch.job_id, candidate_ids=candidate_ids, gate=gate_values)
                    await self._finalize_ledger(lease_token, result, now, len(candidate_ids))
                    self._tasks[task_key] = result
                    return result
                if not decision.passed:
                    result = self._result(trigger, "gate_denied", reason="gate_failed",
                                          job_id=batch.job_id, candidate_ids=candidate_ids, gate=gate_values)
                    await self._finalize_ledger(lease_token, result, now, len(candidate_ids))
                    self._tasks[task_key] = result
                    return result
        except AdapterAutomationError:
            result = self._result(trigger, "failed", reason="gate_adapter_error",
                                  job_id=batch.job_id, candidate_ids=candidate_ids, gate=gate_values)
            await self._finalize_ledger(lease_token, result, now, len(candidate_ids))
            self._tasks[task_key] = result
            return result
        if not self.experiment_enabled:
            result = self._result(trigger, "candidate_created", reason="auto experiment creation is disabled",
                                  job_id=batch.job_id, candidate_ids=candidate_ids, gate=gate_values)
            await self._finalize_ledger(lease_token, result, now, len(candidate_ids))
            self._tasks[task_key] = result
            return result
        if trigger.env == "prod":
            result = self._result(trigger, "human_review_required", reason="production requires independent review",
                                  job_id=batch.job_id, candidate_ids=candidate_ids, gate=gate_values)
            await self._finalize_ledger(lease_token, result, now, len(candidate_ids))
            self._tasks[task_key] = result
            return result
        try:
            experiment_lineage = {
                "trigger": trigger.lineage(),
                "optimization_job": {"job_id": batch.job_id},
                "candidates": [{"candidate_id": item} for item in candidate_ids],
                "gate": gate_values,
            }
            receipt = _experiment_receipt(await _call(
                self.experiment_service,
                ExperimentRequest(trigger, batch.job_id, candidate_ids, "shadow", experiment_lineage),
                ("create", "run", "create_experiment")), trigger=trigger)
        except (AdapterAutomationError, AutomationError):
            result = self._result(trigger, "failed", reason="experiment_adapter_error",
                                  job_id=batch.job_id, candidate_ids=candidate_ids, gate=gate_values)
            await self._finalize_ledger(lease_token, result, now, len(candidate_ids))
            self._tasks[task_key] = result
            return result
        result = self._result(trigger, "experiment_created", job_id=batch.job_id,
                              candidate_ids=candidate_ids, experiment_id=receipt.experiment_id,
                              experiment_mode=receipt.mode,
                              gate=gate_values)
        await self._finalize_ledger(lease_token, result, now, len(candidate_ids))
        self._tasks[task_key] = result
        return result

    def replay(self, event_id: str, *, tenant_id: str, env: str) -> AutomationResult:
        result = self._tasks.get((tenant_id, env, event_id))
        if result is None:
            raise AutomationError("automation task does not exist")
        trigger = result.lineage.get("trigger", {})
        return result


TriggerEvent = AutomationTrigger
AutomationOrchestrator = ContinuousAutomation
RedisBackedAutomationLedger = RedisAutomationLedger
AutomationDecision = AutomationReservation


__all__ = [
    "AUTO_CANDIDATE_ENABLED", "AUTO_EXPERIMENT_ENABLED", "AutomationError",
    "AutomationLedger", "AutomationLedgerUnavailable", "AutomationLedgerInvalid",
    "AutomationReservation",
    "AutomationResult", "AutomationTrigger", "CandidateBatch", "CandidateProposal",
    "CandidateRequest", "ContinuousAutomation", "ExperimentReceipt",
    "ExperimentRequest", "GateDecision", "GateRequest", "PaceBudgetDecision",
    "PaceBudgetRequest", "AdapterAutomationError", "VALID_TRIGGERS",
    "InMemoryAutomationLedger", "RedisAutomationLedger",
    "RedisBackedAutomationLedger", "AutomationDecision",
    "TriggerEvent", "AutomationOrchestrator",
]
