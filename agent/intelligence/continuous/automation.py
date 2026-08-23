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
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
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
        max_triggers_per_week: int = 10,
        weekly_budget: float = 100.0,
    ) -> None:
        for port, name in ((candidate_factory, "candidate_factory"), (gate, "gate"),
                           (pacing_budget, "pacing_budget"), (experiment_service, "experiment_service")):
            if not callable(port) and not any(callable(getattr(port, method, None))
                                              for method in ("create", "build", "create_job", "create_candidates",
                                                             "create_experiment", "evaluate", "check", "allow",
                                                             "authorize", "run")):
                raise AutomationError(f"{name} port is required")
        if not isinstance(dedupe_window_seconds, (int, float)) or dedupe_window_seconds < 0:
            raise AutomationError("dedupe window must be non-negative")
        if not isinstance(max_candidates_per_week, int) or max_candidates_per_week < 1:
            raise AutomationError("max_candidates_per_week must be positive")
        if not isinstance(max_triggers_per_week, int) or max_triggers_per_week < 1:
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
        self.max_triggers_per_week = max_triggers_per_week
        self.weekly_budget = _finite(weekly_budget, "weekly_budget")
        self._dedupe: dict[tuple[str, str, str, str, str], datetime] = {}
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
        prior_at = self._dedupe.get(trigger.scope)
        if prior_at is not None and (now - prior_at).total_seconds() < self.dedupe_window_seconds:
            return self._result(trigger, "duplicate", reason="trigger is inside dedupe window")
        counter = self._counter(trigger, now)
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
        lineage = {"trigger": trigger.lineage()}
        try:
            batch = _candidate_batch(await _call(
                self.candidate_factory,
                CandidateRequest(trigger, lineage, self.max_candidates_per_week),
                ("create", "build", "create_job", "create_candidates")),
                expected_scope=(trigger.tenant_id, trigger.env, trigger.source, trigger.version))
        except AdapterAutomationError:
            return self._result(trigger, "failed", reason="candidate_adapter_error")
        if counter["candidates"] + len(batch.candidates) > self.max_candidates_per_week:
            return self._result(trigger, "budget_denied", reason="weekly candidate limit reached")
        counter["candidates"] += len(batch.candidates)
        counter["triggers"] += 1
        counter["spend"] += estimated_cost
        self._dedupe[trigger.scope] = now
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
                    self._tasks[task_key] = result
                    return result
                if not decision.divergence_known:
                    result = self._result(trigger, "gate_denied", reason="divergence_unknown",
                                          job_id=batch.job_id, candidate_ids=candidate_ids, gate=gate_values)
                    self._tasks[task_key] = result
                    return result
                if not decision.passed:
                    result = self._result(trigger, "gate_denied", reason="gate_failed",
                                          job_id=batch.job_id, candidate_ids=candidate_ids, gate=gate_values)
                    self._tasks[task_key] = result
                    return result
        except AdapterAutomationError:
            result = self._result(trigger, "failed", reason="gate_adapter_error",
                                  job_id=batch.job_id, candidate_ids=candidate_ids, gate=gate_values)
            self._tasks[task_key] = result
            return result
        if not self.experiment_enabled:
            result = self._result(trigger, "candidate_created", reason="auto experiment creation is disabled",
                                  job_id=batch.job_id, candidate_ids=candidate_ids, gate=gate_values)
            self._tasks[task_key] = result
            return result
        if trigger.env == "prod":
            result = self._result(trigger, "human_review_required", reason="production requires independent review",
                                  job_id=batch.job_id, candidate_ids=candidate_ids, gate=gate_values)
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
            self._tasks[task_key] = result
            return result
        result = self._result(trigger, "experiment_created", job_id=batch.job_id,
                              candidate_ids=candidate_ids, experiment_id=receipt.experiment_id,
                              experiment_mode=receipt.mode,
                              gate=gate_values)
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


__all__ = [
    "AUTO_CANDIDATE_ENABLED", "AUTO_EXPERIMENT_ENABLED", "AutomationError",
    "AutomationResult", "AutomationTrigger", "CandidateBatch", "CandidateProposal",
    "CandidateRequest", "ContinuousAutomation", "ExperimentReceipt",
    "ExperimentRequest", "GateDecision", "GateRequest", "PaceBudgetDecision",
    "PaceBudgetRequest", "AdapterAutomationError", "VALID_TRIGGERS",
    "TriggerEvent", "AutomationOrchestrator",
]
