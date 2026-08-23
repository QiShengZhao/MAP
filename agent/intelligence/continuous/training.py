"""Continuous training trigger orchestration (3G1-1/3G1-2).

This module is a scheduler-facing coordinator, not a trainer or a deployment
system.  Every stage is an injected adapter so manual and automatic triggers
use exactly the same data, quality, training, evaluation and rollout path.
The first write stage (training task creation) is behind an explicit approval
value object; shadow, canary and production are never inferred from a boolean
or silently promoted.  No network, GPU, ORM, registry or experiment client is
created here.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import math
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from numbers import Real
from typing import Any, Awaitable, Callable, Mapping, Protocol


CONTINUOUS_TRAINING_ENABLED = False
VALID_TRIGGERS = frozenset({
    "manual", "scheduled", "threshold", "drift", "performance",
})
VALID_ENVS = frozenset({"sim", "prod"})
VALID_APPROVER_ROLES = frozenset({
    "human_reviewer", "tenant_admin", "release_manager",
})
STAGES = (
    "data_window", "dataset_build", "quality_gate", "training",
    "model_eval", "shadow", "canary", "production",
)
WRITE_STAGES = frozenset({"training", "shadow", "canary", "production"})


class ContinuousTrainingError(ValueError):
    """Invalid trigger, scope, adapter output or approval evidence."""


def _required(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ContinuousTrainingError(f"{name} is required")
    return value.strip()


def _finite(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ContinuousTrainingError(f"{name} must be finite")
    value = float(value)
    if not math.isfinite(value):
        raise ContinuousTrainingError(f"{name} must be finite")
    return value


def _utc(value: datetime | None = None) -> datetime:
    value = value or datetime.now(timezone.utc)
    if not isinstance(value, datetime):
        raise ContinuousTrainingError("occurred_at must be a datetime")
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _jsonable(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in sorted(
            value.items(), key=lambda pair: str(pair[0]))}
    if isinstance(value, (tuple, list)):
        return [_jsonable(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


_SENSITIVE_MARKERS = (
    "token", "password", "secret", "credential", "api_key",
    "apikey", "authorization",
)


def _safe_output(value: Any) -> Any:
    """Make adapter evidence safe before it enters a report or lineage."""
    value = _jsonable(value)
    if isinstance(value, Mapping):
        safe = {}
        for key, item in value.items():
            key_text = str(key).lower().replace("-", "_")
            if any(marker in key_text for marker in _SENSITIVE_MARKERS):
                safe[key] = "[REDACTED]"
            else:
                safe[key] = _safe_output(item)
        return safe
    if isinstance(value, list):
        return [_safe_output(item) for item in value]
    if isinstance(value, str) and any(marker in value.lower() for marker in _SENSITIVE_MARKERS):
        return "[REDACTED]"
    return value


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(
        _jsonable(value), sort_keys=True, separators=(",", ":"),
    ).encode()).hexdigest()


@dataclass(frozen=True)
class ApprovalEvidence:
    """Explicit human approval required before any training/write stage."""

    tenant_id: str
    env: str
    task_key: str
    task_version: int
    approved_by: str
    role: str
    granted: bool
    approved_at: datetime
    reason: str
    proposal_ref: str

    def __post_init__(self) -> None:
        _required(self.tenant_id, "approval tenant_id")
        if self.env not in VALID_ENVS:
            raise ContinuousTrainingError("approval env is unsupported")
        _required(self.task_key, "approval task_key")
        if (isinstance(self.task_version, bool) or
                not isinstance(self.task_version, int) or self.task_version < 1):
            raise ContinuousTrainingError("approval task_version must be positive")
        _required(self.approved_by, "approved_by")
        if self.role not in VALID_APPROVER_ROLES:
            raise ContinuousTrainingError("approval role is not authorized")
        if self.granted is not True:
            raise ContinuousTrainingError("approval must be granted")
        _required(self.reason, "approval reason")
        _required(self.proposal_ref, "proposal_ref")
        object.__setattr__(self, "approved_at", _utc(self.approved_at))

    def as_dict(self) -> dict[str, Any]:
        return {
            "tenant_id": self.tenant_id,
            "env": self.env,
            "task_key": self.task_key,
            "task_version": self.task_version,
            "approved_by": self.approved_by,
            "role": self.role,
            "granted": self.granted,
            "approved_at": self.approved_at.isoformat(),
            "reason": self.reason,
            "proposal_ref": self.proposal_ref,
        }


@dataclass(frozen=True)
class TriggerEvent:
    event_id: str
    tenant_id: str
    env: str
    task_key: str
    task_version: int
    trigger: str
    occurred_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    metadata: Mapping[str, Any] = field(default_factory=dict)
    approval: ApprovalEvidence | None = None

    def __post_init__(self) -> None:
        for value, name in ((self.event_id, "event_id"),
                            (self.tenant_id, "tenant_id"),
                            (self.task_key, "task_key")):
            _required(value, name)
        if self.env not in VALID_ENVS:
            raise ContinuousTrainingError(f"unsupported env: {self.env!r}")
        if self.trigger not in VALID_TRIGGERS:
            raise ContinuousTrainingError(f"unknown training trigger: {self.trigger!r}")
        if (isinstance(self.task_version, bool) or
                not isinstance(self.task_version, int) or self.task_version < 1):
            raise ContinuousTrainingError("task_version must be a positive integer")
        if not isinstance(self.metadata, Mapping):
            raise ContinuousTrainingError("trigger metadata must be an object")
        if not isinstance(self.occurred_at, datetime):
            raise ContinuousTrainingError("occurred_at must be a datetime")
        if self.approval is not None and not isinstance(self.approval, ApprovalEvidence):
            raise ContinuousTrainingError("approval must be ApprovalEvidence")
        object.__setattr__(self, "occurred_at", _utc(self.occurred_at))

    @property
    def scope(self) -> tuple[str, str, str, int]:
        return self.tenant_id, self.env, self.task_key, self.task_version

    @property
    def dedupe_scope(self) -> tuple[str, str, str, int, str]:
        # event_id is lineage/idempotency identity, deliberately not a storm
        # dimension: a producer may emit many event IDs for one trigger window.
        return (*self.scope, self.trigger)

    def as_lineage(self) -> dict[str, Any]:
        return {
            "trigger_event_id": self.event_id,
            "tenant_id": self.tenant_id,
            "env": self.env,
            "task_key": self.task_key,
            "task_version": self.task_version,
            "trigger": self.trigger,
        }


@dataclass(frozen=True)
class StageRecord:
    stage: str
    status: str
    lineage: Mapping[str, Any]
    output: Any = None
    error_code: str | None = None


@dataclass(frozen=True)
class TrainingJob:
    job_id: str
    tenant_id: str
    env: str
    task_key: str
    task_version: int
    trigger: str
    status: str
    lineage: Mapping[str, Any]
    approval: Mapping[str, Any] | None


@dataclass(frozen=True)
class ContinuousTrainingReport:
    status: str
    event: TriggerEvent
    job: TrainingJob | None
    stages: tuple[StageRecord, ...]
    failed_stage: str | None = None
    error_code: str | None = None
    deduplicated: bool = False

    @property
    def fail_closed(self) -> bool:
        return self.status not in {"completed", "completed_shadow"}

    @property
    def approved(self) -> bool:
        return self.status == "completed"

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "event": _jsonable(self.event.__dict__),
            "job": _jsonable(self.job.__dict__) if self.job else None,
            "stages": [_jsonable(stage.__dict__) for stage in self.stages],
            "failed_stage": self.failed_stage,
            "error_code": self.error_code,
            "deduplicated": self.deduplicated,
        }


class StageAdapter(Protocol):
    def __call__(self, **kwargs: Any) -> Any: ...


class StageResult(Protocol):
    passed: bool


def _stage_passed(value: Any) -> bool:
    if isinstance(value, Mapping):
        if "passed" not in value:
            raise ContinuousTrainingError("stage result must declare passed")
        if not isinstance(value["passed"], bool):
            raise ContinuousTrainingError("stage passed must be boolean")
        return value["passed"]
    if hasattr(value, "passed"):
        passed = getattr(value, "passed")
        if not isinstance(passed, bool):
            raise ContinuousTrainingError("stage passed must be boolean")
        return passed
    raise ContinuousTrainingError("stage result must declare passed")


async def _invoke(adapter: Any, *, event: TriggerEvent, job: TrainingJob | None,
                  stage: str, context: Mapping[str, Any]) -> Any:
    try:
        params = inspect.signature(adapter).parameters
    except (TypeError, ValueError):
        params = {}
    values = {"event": event, "job": job, "stage": stage, "context": context}
    if any(param.kind == inspect.Parameter.VAR_KEYWORD
           for param in params.values()):
        output = adapter(**values)
    elif params:
        kwargs = {name: values[name] for name in values if name in params}
        output = adapter(**kwargs) if kwargs else adapter(event)
    else:
        output = adapter(event)
    return await output if inspect.isawaitable(output) else output


async def _check_approval(checker: Any, event: TriggerEvent,
                          evidence: ApprovalEvidence) -> bool:
    """Call the injected authority with the complete event and evidence."""
    try:
        params = inspect.signature(checker).parameters
    except (TypeError, ValueError):
        params = {}
    values = {"event": event, "evidence": evidence, "approval": evidence}
    if any(param.kind == inspect.Parameter.VAR_KEYWORD
           for param in params.values()):
        result = checker(**values)
    elif params:
        kwargs = {name: values[name] for name in values if name in params}
        result = checker(**kwargs) if kwargs else checker(event, evidence)
    else:
        result = checker(event, evidence)
    result = await result if inspect.isawaitable(result) else result
    return result is True


class ContinuousTrainingService:
    """Run a new continuous-training trigger through one injected path."""

    def __init__(self, *, adapters: Mapping[str, StageAdapter],
                 approval_checker: Callable[..., bool | Awaitable[bool]],
                 enabled: bool = CONTINUOUS_TRAINING_ENABLED,
                 dedupe_window: timedelta = timedelta(minutes=15),
                 observation_window: timedelta = timedelta(hours=1),
                 weekly_quota: int = 1,
                 clock: Callable[[], datetime] | None = None) -> None:
        if not isinstance(adapters, Mapping):
            raise ContinuousTrainingError("stage adapters are required")
        unknown = set(adapters) - set(STAGES)
        if unknown:
            raise ContinuousTrainingError(f"unknown stage adapter(s): {sorted(unknown)}")
        if any(not callable(adapter) for adapter in adapters.values()):
            raise ContinuousTrainingError("stage adapters must be callable")
        if not callable(approval_checker):
            raise ContinuousTrainingError("approval_checker is required")
        if clock is not None and not callable(clock):
            raise ContinuousTrainingError("clock must be callable")
        if dedupe_window.total_seconds() < 0:
            raise ContinuousTrainingError("dedupe_window cannot be negative")
        if observation_window.total_seconds() <= 0:
            raise ContinuousTrainingError("observation_window must be positive")
        if isinstance(weekly_quota, bool) or not isinstance(weekly_quota, int) or weekly_quota < 1:
            raise ContinuousTrainingError("weekly_quota must be positive")
        self.adapters = dict(adapters)
        self.approval_checker = approval_checker
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.enabled = bool(enabled)
        self.dedupe_window = dedupe_window
        self.observation_window = observation_window
        self.weekly_quota = weekly_quota
        self._recent: dict[tuple[str, str, str, int, str],
                           tuple[datetime, ContinuousTrainingReport]] = {}
        self._started: dict[tuple[str, str, str, int], list[datetime]] = {}

    def _now(self) -> datetime:
        return _utc(self.clock())

    def _job_id(self, event: TriggerEvent) -> str:
        return "continuous-training:" + _digest({
            "scope": event.scope, "trigger": event.trigger,
            "event_id": event.event_id,
        })

    def _record(self, event: TriggerEvent, status: str, stages: list[StageRecord],
                job: TrainingJob | None = None, *, failed_stage: str | None = None,
                error_code: str | None = None, deduplicated: bool = False) -> ContinuousTrainingReport:
        return ContinuousTrainingReport(
            status=status, event=event, job=job, stages=tuple(stages),
            failed_stage=failed_stage, error_code=error_code,
            deduplicated=deduplicated)

    def _throttle(self, event: TriggerEvent, now: datetime) -> str | None:
        key = (event.tenant_id, event.env, event.task_key, event.task_version)
        started = self._started.get(key, [])
        recent = [stamp for stamp in started if now - stamp <= timedelta(days=7)]
        self._started[key] = recent
        if len(recent) >= self.weekly_quota:
            return "weekly_quota_exceeded"
        if recent and now - max(recent) < 2 * self.observation_window:
            return "retrain_interval_not_ready"
        return None

    async def run(self, event: TriggerEvent) -> ContinuousTrainingReport:
        if not isinstance(event, TriggerEvent):
            raise ContinuousTrainingError("run requires TriggerEvent")
        now = self._now()
        if event.occurred_at > now + timedelta(minutes=5):
            raise ContinuousTrainingError("occurred_at is unreasonably in the future")
        previous = self._recent.get(event.dedupe_scope)
        if previous is not None and 0 <= (now - previous[0]).total_seconds() <= self.dedupe_window.total_seconds():
            return self._record(
                event, previous[1].status, list(previous[1].stages), previous[1].job,
                failed_stage=previous[1].failed_stage,
                error_code=previous[1].error_code, deduplicated=True)
        if not self.enabled:
            return self._record(event, "disabled", [], error_code="continuous_training_disabled")
        throttled = self._throttle(event, now)
        if throttled:
            return self._record(event, "throttled", [], error_code=throttled)

        stages: list[StageRecord] = []
        context: dict[str, Any] = {"event_lineage": event.as_lineage()}
        parent_lineage = event.as_lineage()
        # Data discovery, dataset construction and quality evaluation are the
        # only pre-job stages.  Thus a failed quality gate cannot create a
        # TrainingJob or consume quota.
        for stage in STAGES[:3]:
            adapter = self.adapters.get(stage)
            if adapter is None:
                report = self._record(event, "failed", stages,
                                      failed_stage=stage,
                                      error_code=f"missing_adapter:{stage}")
                return report
            try:
                output = await _invoke(adapter, event=event, job=None,
                                       stage=stage, context=context)
                if stage == "quality_gate" and not _stage_passed(output):
                    stages.append(StageRecord(
                        stage=stage, status="rejected", lineage=parent_lineage,
                        output=_safe_output(output), error_code="quality_gate_rejected"))
                    report = self._record(event, "quality_rejected", stages,
                                          failed_stage=stage,
                                          error_code="quality_gate_rejected")
                    return report
                stages.append(StageRecord(stage=stage, status="completed",
                                          lineage=parent_lineage,
                                          output=_safe_output(output)))
                context[stage] = output
            except Exception as exc:
                stages.append(StageRecord(stage=stage, status="failed",
                                          lineage=parent_lineage,
                                          error_code=f"adapter_failed:{stage}"))
                report = self._record(event, "failed", stages,
                                      failed_stage=stage,
                                      error_code=f"adapter_failed:{stage}")
                return report

        if event.approval is None:
            return self._record(event, "awaiting_approval", stages,
                                error_code="approval_required_before_training")
        evidence = event.approval
        if (evidence.tenant_id, evidence.env, evidence.task_key,
                evidence.task_version) != event.scope:
            return self._record(event, "approval_rejected", stages,
                                error_code="approval_scope_mismatch")
        try:
            authorized = await _check_approval(
                self.approval_checker, event, evidence)
        except Exception:
            authorized = False
        if not authorized:
            return self._record(event, "approval_rejected", stages,
                                error_code="approval_not_authorized")
        approval = event.approval.as_dict()
        context["approval"] = approval
        job_id = self._job_id(event)
        job = TrainingJob(
            job_id=job_id, tenant_id=event.tenant_id, env=event.env,
            task_key=event.task_key, task_version=event.task_version,
            trigger=event.trigger, status="queued",
            lineage={**parent_lineage, "job_id": job_id}, approval=approval)
        self._started.setdefault(
            (event.tenant_id, event.env, event.task_key, event.task_version),
        ).append(now)

        for stage in STAGES[3:]:
            if event.env == "sim" and stage in {"canary", "production"}:
                report = self._record(
                    event, "completed_shadow", stages, replace(job, status="shadow"))
                self._recent[event.dedupe_scope] = (now, report)
                return report
            adapter = self.adapters.get(stage)
            if adapter is None:
                report = self._record(event, "failed", stages,
                                      replace(job, status="failed"),
                                      failed_stage=stage,
                                      error_code=f"missing_adapter:{stage}")
                self._recent[event.dedupe_scope] = (now, report)
                return report
            try:
                output = await _invoke(adapter, event=event, job=job,
                                       stage=stage, context=context)
                if not _stage_passed(output):
                    stages.append(StageRecord(
                        stage=stage, status="rejected", lineage={**parent_lineage,
                                                                  "job_id": job_id},
                        output=_safe_output(output), error_code=f"stage_rejected:{stage}"))
                    report = self._record(event, "failed", stages,
                                          replace(job, status="failed"),
                                          failed_stage=stage,
                                          error_code=f"stage_rejected:{stage}")
                    self._recent[event.dedupe_scope] = (now, report)
                    return report
                stages.append(StageRecord(
                    stage=stage, status="completed", lineage={**parent_lineage,
                                                               "job_id": job_id},
                    output=_safe_output(output)))
                context[stage] = output
            except Exception:
                stages.append(StageRecord(
                    stage=stage, status="failed", lineage={**parent_lineage,
                                                            "job_id": job_id},
                    error_code=f"adapter_failed:{stage}"))
                report = self._record(event, "failed", stages,
                                      replace(job, status="failed"),
                                      failed_stage=stage,
                                      error_code=f"adapter_failed:{stage}")
                self._recent[event.dedupe_scope] = (now, report)
                return report
        job = TrainingJob(
            job_id=job.job_id, tenant_id=job.tenant_id, env=job.env,
            task_key=job.task_key, task_version=job.task_version,
            trigger=job.trigger, status="completed", lineage=job.lineage,
            approval=job.approval)
        report = self._record(event, "completed", stages, job)
        self._recent[event.dedupe_scope] = (now, report)
        return report

    handle = run


__all__ = [
    "ApprovalEvidence", "CONTINUOUS_TRAINING_ENABLED", "ContinuousTrainingError",
    "ContinuousTrainingReport", "ContinuousTrainingService", "STAGES",
    "TrainingJob", "TriggerEvent", "VALID_APPROVER_ROLES", "VALID_ENVS",
    "VALID_TRIGGERS",
]
