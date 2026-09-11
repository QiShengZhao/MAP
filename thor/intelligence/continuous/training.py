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
import uuid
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


class PacingLedgerUnavailable(RuntimeError):
    """The pacing authority could not be reached (always fail closed)."""


@dataclass(frozen=True)
class PacingDecision:
    """Atomic outcome of asking the pacing authority for a training lease."""

    granted: bool
    reason: str | None = None
    token: str | None = None
    existing: Mapping[str, Any] | None = None


_VALID_PACING_REASONS = frozenset({
    "deduplicated", "weekly_quota_exceeded", "retrain_interval_not_ready",
    "pacing_not_ready",
})


def _valid_pacing_decision(value: Any) -> bool:
    """Validate untrusted authority output before it reaches orchestration."""
    if not isinstance(value, PacingDecision):
        return False
    if value.granted:
        return isinstance(value.token, str) and bool(value.token)
    if not isinstance(value.reason, str) or value.reason not in _VALID_PACING_REASONS:
        return False
    if value.reason == "deduplicated" and not isinstance(value.existing, Mapping):
        return False
    return True


class PacingLedger(Protocol):
    async def lookup(self, *, event: "TriggerEvent", now: datetime,
                     dedupe_window: timedelta) -> Mapping[str, Any] | None: ...

    async def reserve(self, *, event: "TriggerEvent", now: datetime,
                      dedupe_window: timedelta,
                      observation_window: timedelta, weekly_quota: int,
                      job_id: str) -> PacingDecision: ...

    async def finalize(self, *, token: str, report: "ContinuousTrainingReport",
                       now: datetime, dedupe_window: timedelta) -> None: ...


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


def _report_snapshot(report: ContinuousTrainingReport) -> dict[str, Any]:
    """Minimal, safe record kept behind a dedupe key.

    In particular, never persist task_key, approval evidence, adapter output,
    or lineage: Redis is an authority for pacing, not a report archive.
    """
    job_id = report.job.job_id if report.job else None
    job_status = report.job.status if report.job else None
    return {
        "status": report.status,
        "job_id": job_id,
        "job_status": job_status,
        "stages": [{"stage": stage.stage, "status": stage.status,
                    "error_code": stage.error_code}
                   for stage in report.stages],
        "failed_stage": report.failed_stage,
        "error_code": report.error_code,
    }


def _report_from_snapshot(event: TriggerEvent, value: Mapping[str, Any]) -> ContinuousTrainingReport:
    """Rehydrate a prior result without persisting the original sensitive event."""
    job_id = value.get("job_id")
    job_status = value.get("job_status")
    job = None
    if isinstance(job_id, str) and job_id:
        job = TrainingJob(
            job_id=job_id, tenant_id=event.tenant_id, env=event.env,
            task_key=event.task_key, task_version=event.task_version,
            trigger=event.trigger, status=str(job_status or "queued"),
            lineage={**event.as_lineage(), "job_id": job_id}, approval=None)
    stages = tuple(StageRecord(
        stage=str(stage.get("stage", "unknown")),
        status=str(stage.get("status", "completed")),
        lineage=event.as_lineage(), output=None,
        error_code=stage.get("error_code"))
        for stage in value.get("stages", ()) if isinstance(stage, Mapping))
    status = str(value.get("status") or "deduplicated")
    if status == "in_progress":
        # Another process owns the lease.  This is deliberately a safe stop,
        # not a second training attempt.
        status = "deduplicated"
    return ContinuousTrainingReport(
        status=status, event=event, job=job, stages=stages,
        failed_stage=value.get("failed_stage"), error_code=value.get("error_code"),
        deduplicated=True)


class InMemoryPacingLedger:
    """Default compatibility ledger; injectable so tests can share one instance."""

    def __init__(self) -> None:
        self._dedupe: dict[tuple[str, str, str, int, str], tuple[datetime, dict[str, Any]]] = {}
        self._started: dict[tuple[str, str, str, int, str], list[datetime]] = {}

    @staticmethod
    def _key(event: TriggerEvent) -> tuple[str, str, str, int, str]:
        return event.dedupe_scope

    @staticmethod
    def _pacing_key(event: TriggerEvent) -> tuple[str, str, str, int]:
        # Dedupe is trigger-specific; the retrain interval and weekly budget
        # cover every trigger for one task/version.
        return event.scope

    async def lookup(self, *, event: TriggerEvent, now: datetime,
                     dedupe_window: timedelta) -> Mapping[str, Any] | None:
        found = self._dedupe.get(self._key(event))
        if found is None:
            return None
        stamp, payload = found
        age = (now - stamp).total_seconds()
        if age < 0 or age > dedupe_window.total_seconds():
            self._dedupe.pop(self._key(event), None)
            return None
        return payload

    async def reserve(self, *, event: TriggerEvent, now: datetime,
                      dedupe_window: timedelta,
                      observation_window: timedelta, weekly_quota: int,
                      job_id: str) -> PacingDecision:
        existing = await self.lookup(event=event, now=now, dedupe_window=dedupe_window)
        if existing is not None:
            return PacingDecision(False, "deduplicated", existing=existing)
        key = self._pacing_key(event)
        started = [stamp for stamp in self._started.get(key, [])
                   if now - stamp <= timedelta(days=7)]
        self._started[key] = started
        if len(started) >= weekly_quota:
            return PacingDecision(False, "weekly_quota_exceeded")
        if started and now - max(started) < 2 * observation_window:
            return PacingDecision(False, "retrain_interval_not_ready")
        token = uuid.uuid4().hex
        started.append(now)
        self._dedupe[self._key(event)] = (
            now, {"status": "in_progress", "job_id": job_id, "token": token})
        return PacingDecision(True, token=token)

    async def check(self, *, event: TriggerEvent, now: datetime,
                    dedupe_window: timedelta, observation_window: timedelta,
                    weekly_quota: int) -> PacingDecision:
        existing = await self.lookup(event=event, now=now, dedupe_window=dedupe_window)
        if existing is not None:
            return PacingDecision(False, "deduplicated", existing=existing)
        key = self._pacing_key(event)
        started = [stamp for stamp in self._started.get(key, [])
                   if now - stamp <= timedelta(days=7)]
        self._started[key] = started
        if len(started) >= weekly_quota:
            return PacingDecision(False, "weekly_quota_exceeded")
        if started and now - max(started) < 2 * observation_window:
            return PacingDecision(False, "retrain_interval_not_ready")
        return PacingDecision(True, token="preflight")

    async def finalize(self, *, token: str, report: ContinuousTrainingReport,
                       now: datetime, dedupe_window: timedelta) -> None:
        for key, (stamp, payload) in list(self._dedupe.items()):
            if payload.get("token") == token:
                # Keep the original lease timestamp, so completion cannot
                # extend a dedupe storm indefinitely.
                self._dedupe[key] = (stamp, _report_snapshot(report))
                return


class RedisPacingLedger:
    """Redis-backed atomic pacing authority for multi-process schedulers.

    The Lua reservation checks dedupe, interval and weekly budget then writes
    the reservation and sorted-set member in one Redis operation.  Keys are
    SHA-256 digests; raw task keys never enter Redis key names or errors.
    """

    _RESERVE_LUA = """
local existing = redis.call('GET', KEYS[1])
if existing then return {2, existing} end
local now = tonumber(ARGV[1])
local weekly = tonumber(ARGV[2])
local interval = tonumber(ARGV[3])
local quota = tonumber(ARGV[4])
local token = ARGV[5]
redis.call('ZREMRANGEBYSCORE', KEYS[2], '-inf', now - weekly)
local count = redis.call('ZCARD', KEYS[2])
if count >= quota then return {0, 'weekly_quota_exceeded'} end
local latest = redis.call('ZRANGE', KEYS[2], -1, -1, 'WITHSCORES')
if #latest > 1 and now - tonumber(latest[2]) < interval then
  return {0, 'retrain_interval_not_ready'}
end
redis.call('ZADD', KEYS[2], now, token)
redis.call('PEXPIRE', KEYS[2], tonumber(ARGV[6]))
redis.call('PSETEX', KEYS[1], tonumber(ARGV[7]), ARGV[8])
return {1, token}
"""
    _FINALIZE_LUA = """
local remaining = redis.call('PTTL', KEYS[1])
if remaining > 0 then
  -- Preserve the reservation's original expiry.  Finalization must not
  -- extend (or resurrect) a dedupe window after a long-running job.
  redis.call('PSETEX', KEYS[1], remaining, ARGV[2])
end
return remaining
"""
    _CHECK_LUA = """
local existing = redis.call('GET', KEYS[1])
if existing then return {2, existing} end
local now = tonumber(ARGV[1])
local weekly = tonumber(ARGV[2])
local interval = tonumber(ARGV[3])
local quota = tonumber(ARGV[4])
redis.call('ZREMRANGEBYSCORE', KEYS[2], '-inf', now - weekly)
if redis.call('ZCARD', KEYS[2]) >= quota then return {0, 'weekly_quota_exceeded'} end
local latest = redis.call('ZRANGE', KEYS[2], -1, -1, 'WITHSCORES')
if #latest > 1 and now - tonumber(latest[2]) < interval then
  return {0, 'retrain_interval_not_ready'}
end
return {1, ''}
"""

    def __init__(self, redis_client: Any | None = None,
                 *, key_prefix: str = "continuous-training:pacing:v1") -> None:
        if redis_client is None:
            try:
                from thor_platform import redis_client as infra_redis
                redis_client = infra_redis.redis_client
            except Exception as exc:  # pragma: no cover - import environment
                raise PacingLedgerUnavailable("pacing authority unavailable") from exc
        self.redis = redis_client
        self.key_prefix = key_prefix
        self._tokens: dict[str, str] = {}

    def _keys(self, event: TriggerEvent) -> tuple[str, str]:
        # Dedupe includes trigger, while pacing spans all trigger kinds for a
        # task/version.  Hash each complete scope; task_key is never exposed.
        dedupe = _digest((self.key_prefix, "dedupe", *event.dedupe_scope))
        pacing = _digest((self.key_prefix, "pacing", *event.scope))
        return f"{self.key_prefix}:d:{dedupe}", f"{self.key_prefix}:p:{pacing}"

    @staticmethod
    def _decode(value: Any) -> str:
        return value.decode() if isinstance(value, bytes) else str(value)

    async def lookup(self, *, event: TriggerEvent, now: datetime,
                     dedupe_window: timedelta) -> Mapping[str, Any] | None:
        del now  # Redis TTL is authoritative for persistence.
        key, _ = self._keys(event)
        try:
            raw = await self.redis.get(key)
        except Exception as exc:
            raise PacingLedgerUnavailable("pacing authority unavailable") from exc
        if raw is None:
            return None
        try:
            value = json.loads(self._decode(raw))
            return value if isinstance(value, Mapping) else None
        except (TypeError, ValueError) as exc:
            raise PacingLedgerUnavailable("pacing authority unavailable") from exc

    async def reserve(self, *, event: TriggerEvent, now: datetime,
                      dedupe_window: timedelta,
                      observation_window: timedelta, weekly_quota: int,
                      job_id: str) -> PacingDecision:
        dedupe_key, pacing_key = self._keys(event)
        now_ms = int(_utc(now).timestamp() * 1000)
        weekly_ms = 7 * 24 * 60 * 60 * 1000
        interval_ms = int(2 * observation_window.total_seconds() * 1000)
        dedupe_ms = max(1, int(dedupe_window.total_seconds() * 1000))
        # Keep interval history for whichever rule has the longer lifetime.
        starts_ttl = max(weekly_ms, interval_ms) + 60_000
        token = uuid.uuid4().hex
        initial = json.dumps({"status": "in_progress", "job_id": job_id,
                              "token": token}, separators=(",", ":"))
        try:
            result = await self.redis.eval(
                self._RESERVE_LUA, 2, dedupe_key, pacing_key,
                now_ms, weekly_ms, interval_ms, weekly_quota, token,
                starts_ttl, dedupe_ms, initial)
        except Exception as exc:
            raise PacingLedgerUnavailable("pacing authority unavailable") from exc
        try:
            code = int(result[0])
            detail = self._decode(result[1]) if len(result) > 1 else ""
        except (TypeError, ValueError, IndexError) as exc:
            raise PacingLedgerUnavailable("pacing authority unavailable") from exc
        if code == 2:
            try:
                existing = json.loads(detail)
            except (TypeError, ValueError) as exc:
                raise PacingLedgerUnavailable("pacing authority unavailable") from exc
            return PacingDecision(False, "deduplicated", existing=existing)
        if code == 0:
            return PacingDecision(False, detail or "pacing_not_ready")
        if code != 1:
            raise PacingLedgerUnavailable("pacing authority unavailable")
        self._tokens[detail] = dedupe_key
        return PacingDecision(True, token=detail)

    async def check(self, *, event: TriggerEvent, now: datetime,
                    dedupe_window: timedelta, observation_window: timedelta,
                    weekly_quota: int) -> PacingDecision:
        del dedupe_window  # Redis key TTL is the dedupe authority.
        dedupe_key, pacing_key = self._keys(event)
        now_ms = int(_utc(now).timestamp() * 1000)
        interval_ms = int(2 * observation_window.total_seconds() * 1000)
        try:
            result = await self.redis.eval(
                self._CHECK_LUA, 2, dedupe_key, pacing_key,
                now_ms, 7 * 24 * 60 * 60 * 1000, interval_ms, weekly_quota)
            code = int(result[0])
            detail = self._decode(result[1]) if len(result) > 1 else ""
            if code == 2:
                value = json.loads(detail)
                return PacingDecision(False, "deduplicated", existing=value)
            if code == 0:
                return PacingDecision(False, detail)
            return PacingDecision(True, token="preflight")
        except Exception as exc:
            raise PacingLedgerUnavailable("pacing authority unavailable") from exc

    async def finalize(self, *, token: str, report: ContinuousTrainingReport,
                       now: datetime, dedupe_window: timedelta) -> None:
        del now
        # Token is random and therefore safe to use as a lookup value, but the
        # key is found by scanning no data: callers retain the key via token.
        # Keep a token->key map in the instance only for finalize routing; the
        # reservation itself remains authoritative in Redis.
        key = getattr(self, "_tokens", {}).get(token)
        if key is None:
            # reserve records this map; an unknown token is a safe no-op.
            return
        ttl = max(1, int(dedupe_window.total_seconds() * 1000))
        payload = json.dumps(_report_snapshot(report), separators=(",", ":"))
        try:
            await self.redis.eval(self._FINALIZE_LUA, 1, key, ttl, payload)
        except Exception as exc:
            raise PacingLedgerUnavailable("pacing authority unavailable") from exc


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


_QUEUED_JOB_VIEW_FIELDS = frozenset({
    "job_id", "source_job_id", "tenant_id", "env", "version", "trigger",
    "status", "dataset_version_id", "config_id", "idempotent",
})
_QUEUED_RUN_VIEW_FIELDS = frozenset({
    "run_id", "job_id", "tenant_id", "env", "status", "mode",
    "submission_fingerprint", "idempotent",
})
_QUEUED_TRAINING_FIELDS = frozenset({
    "passed", "job_id", "run_id", "view", "idempotent",
})


def _looks_like_submission_receipt(value: Any) -> bool:
    """Recognize a claimed durable submission without trusting it."""
    return isinstance(value, Mapping) and bool(
        {"job_id", "run_id", "view"}.intersection(value))


def _queued_training_receipt(value: Any, *, event: TriggerEvent,
                             job: TrainingJob, context: Mapping[str, Any]) -> bool:
    """Validate the only training result that may stop the main chain queued.

    The generic orchestration contract still supports non-durable test adapters,
    but an adapter which claims to have submitted a TrainingRun must satisfy this
    complete, secret-free projection.  It is deliberately structural rather than
    importing the SQLAlchemy adapter, so the coordinator creates no ORM seam.
    """
    if type(value) is not dict or frozenset(value) != _QUEUED_TRAINING_FIELDS:
        return False
    if value.get("passed") is not True or type(value.get("idempotent")) is not bool:
        return False
    receipt_job_id, receipt_run_id, view = (
        value.get("job_id"), value.get("run_id"), value.get("view"))
    if (not isinstance(receipt_job_id, str) or not receipt_job_id or
            not isinstance(receipt_run_id, str) or not receipt_run_id or
            type(view) is not dict or frozenset(view) != {"job", "run"}):
        return False
    receipt_job, receipt_run = view["job"], view["run"]
    if (type(receipt_job) is not dict or
            frozenset(receipt_job) != _QUEUED_JOB_VIEW_FIELDS or
            type(receipt_run) is not dict or
            frozenset(receipt_run) != _QUEUED_RUN_VIEW_FIELDS):
        return False
    dataset_build = context.get("dataset_build")
    quality_gate = context.get("quality_gate")
    if not isinstance(dataset_build, Mapping) or not isinstance(quality_gate, Mapping):
        return False
    dataset_version_id = dataset_build.get("dataset_version_id")
    if (not isinstance(dataset_version_id, str) or not dataset_version_id or
            quality_gate.get("dataset_version_id") != dataset_version_id):
        return False
    fingerprint = receipt_run.get("submission_fingerprint")
    if (not isinstance(fingerprint, str) or len(fingerprint) != 64 or
            any(char not in "0123456789abcdef" for char in fingerprint)):
        return False
    if (receipt_job_id, receipt_job.get("job_id"), receipt_job.get("source_job_id"),
            receipt_job.get("tenant_id"), receipt_job.get("env"),
            receipt_job.get("version"), receipt_job.get("trigger"),
            receipt_job.get("status"), receipt_job.get("dataset_version_id"),
            receipt_run_id, receipt_run.get("run_id"), receipt_run.get("job_id"),
            receipt_run.get("tenant_id"), receipt_run.get("env"),
            receipt_run.get("status"), receipt_run.get("mode")) != (
                receipt_job_id, receipt_job_id, job.job_id,
                event.tenant_id, event.env, event.task_version, event.trigger,
                "queued", dataset_version_id,
                receipt_run_id, receipt_run_id, receipt_job_id,
                event.tenant_id, event.env, "queued", receipt_run.get("mode")):
        return False
    if (receipt_run.get("mode") not in {"api", "local"} or
            not isinstance(receipt_job.get("config_id"), str) or
            not receipt_job["config_id"] or
            type(receipt_job.get("idempotent")) is not bool or
            type(receipt_run.get("idempotent")) is not bool):
        return False
    return value["idempotent"] is (
        receipt_job["idempotent"] and receipt_run["idempotent"])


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


RedisBackedPacingLedger = RedisPacingLedger


class ContinuousTrainingService:
    """Run a new continuous-training trigger through one injected path."""

    def __init__(self, *, adapters: Mapping[str, StageAdapter],
                 approval_checker: Callable[..., bool | Awaitable[bool]],
                 enabled: bool = CONTINUOUS_TRAINING_ENABLED,
                 dedupe_window: timedelta = timedelta(minutes=15),
                 observation_window: timedelta = timedelta(hours=1),
                 weekly_quota: int = 1,
                 clock: Callable[[], datetime] | None = None,
                 pacing_ledger: PacingLedger | None = None,
                 ledger: PacingLedger | None = None) -> None:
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
        if pacing_ledger is not None and ledger is not None and pacing_ledger is not ledger:
            raise ContinuousTrainingError("only one pacing ledger may be supplied")
        self.pacing_ledger: PacingLedger = (
            pacing_ledger or ledger or InMemoryPacingLedger())
        for name in ("lookup", "reserve", "finalize"):
            if not callable(getattr(self.pacing_ledger, name, None)):
                raise ContinuousTrainingError("pacing ledger is incomplete")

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

    async def _finalize_ledger(self, token: str | None,
                               report: ContinuousTrainingReport,
                               now: datetime) -> None:
        if token is None:
            return
        try:
            await self.pacing_ledger.finalize(
                token=token, report=report, now=now,
                dedupe_window=self.dedupe_window)
        except Exception:
            # The lease was already granted atomically.  Keeping its Redis
            # reservation until TTL expiry is safer than retrying training.
            return

    async def run(self, event: TriggerEvent) -> ContinuousTrainingReport:
        if not isinstance(event, TriggerEvent):
            raise ContinuousTrainingError("run requires TriggerEvent")
        now = self._now()
        if event.occurred_at > now + timedelta(minutes=5):
            raise ContinuousTrainingError("occurred_at is unreasonably in the future")
        if not self.enabled:
            return self._record(event, "disabled", [], error_code="continuous_training_disabled")
        try:
            previous = await self.pacing_ledger.lookup(
                event=event, now=now, dedupe_window=self.dedupe_window)
        except Exception:
            return self._record(event, "throttled", [],
                                error_code="pacing_authority_unavailable")
        if previous is not None and not isinstance(previous, Mapping):
            return self._record(event, "throttled", [],
                                error_code="pacing_authority_invalid")
        if previous is not None:
            return _report_from_snapshot(event, previous)
        # A read-only preflight keeps throttled events from doing expensive
        # data/quality work.  The later reserve remains the authoritative
        # atomic check (and is required for concurrent schedulers).
        check = getattr(self.pacing_ledger, "check", None)
        if callable(check):
            try:
                preflight = await check(
                    event=event, now=now, dedupe_window=self.dedupe_window,
                    observation_window=self.observation_window,
                    weekly_quota=self.weekly_quota)
            except Exception:
                return self._record(event, "throttled", [],
                                    error_code="pacing_authority_unavailable")
            if not _valid_pacing_decision(preflight):
                return self._record(event, "throttled", [],
                                    error_code="pacing_authority_invalid")
            if not preflight.granted:
                if preflight.reason == "deduplicated" and preflight.existing is not None:
                    return _report_from_snapshot(event, preflight.existing)
                return self._record(event, "throttled", [],
                                    error_code=preflight.reason or "pacing_not_ready")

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
        try:
            pacing = await self.pacing_ledger.reserve(
                event=event, now=now, dedupe_window=self.dedupe_window,
                observation_window=self.observation_window,
                weekly_quota=self.weekly_quota, job_id=job_id)
        except Exception:
            return self._record(event, "throttled", stages,
                                error_code="pacing_authority_unavailable")
        if not _valid_pacing_decision(pacing):
            return self._record(event, "throttled", stages,
                                error_code="pacing_authority_invalid")
        if not pacing.granted:
            if pacing.reason == "deduplicated" and pacing.existing is not None:
                return _report_from_snapshot(event, pacing.existing)
            return self._record(event, "throttled", stages,
                                error_code=pacing.reason or "pacing_not_ready")
        job = TrainingJob(
            job_id=job_id, tenant_id=event.tenant_id, env=event.env,
            task_key=event.task_key, task_version=event.task_version,
            trigger=event.trigger, status="queued",
            lineage={**parent_lineage, "job_id": job_id}, approval=approval)
        lease_token = pacing.token

        for stage in STAGES[3:]:
            if event.env == "sim" and stage in {"canary", "production"}:
                report = self._record(
                    event, "completed_shadow", stages, replace(job, status="shadow"))
                await self._finalize_ledger(lease_token, report, now)
                return report
            adapter = self.adapters.get(stage)
            if adapter is None:
                report = self._record(event, "failed", stages,
                                      replace(job, status="failed"),
                                      failed_stage=stage,
                                      error_code=f"missing_adapter:{stage}")
                await self._finalize_ledger(lease_token, report, now)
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
                    await self._finalize_ledger(lease_token, report, now)
                    return report
                if stage == "training" and _looks_like_submission_receipt(output):
                    if not _queued_training_receipt(
                            output, event=event, job=job, context=context):
                        stages.append(StageRecord(
                            stage=stage, status="rejected",
                            lineage={**parent_lineage, "job_id": job_id},
                            error_code="training_receipt_invalid"))
                        report = self._record(
                            event, "failed", stages, replace(job, status="failed"),
                            failed_stage=stage,
                            error_code="training_receipt_invalid")
                        await self._finalize_ledger(lease_token, report, now)
                        return report
                    stages.append(StageRecord(
                        stage=stage, status="queued",
                        lineage={**parent_lineage, "job_id": job_id},
                        output=_safe_output(output)))
                    report = self._record(event, "training_queued", stages, job)
                    await self._finalize_ledger(lease_token, report, now)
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
                await self._finalize_ledger(lease_token, report, now)
                return report
        job = TrainingJob(
            job_id=job.job_id, tenant_id=job.tenant_id, env=job.env,
            task_key=job.task_key, task_version=job.task_version,
            trigger=job.trigger, status="completed", lineage=job.lineage,
            approval=job.approval)
        report = self._record(event, "completed", stages, job)
        await self._finalize_ledger(lease_token, report, now)
        return report

    handle = run


__all__ = [
    "ApprovalEvidence", "CONTINUOUS_TRAINING_ENABLED", "ContinuousTrainingError",
    "ContinuousTrainingReport", "ContinuousTrainingService", "InMemoryPacingLedger",
    "PacingDecision", "PacingLedger", "PacingLedgerUnavailable", "RedisPacingLedger",
    "RedisBackedPacingLedger",
    "STAGES",
    "TrainingJob", "TriggerEvent", "VALID_APPROVER_ROLES", "VALID_ENVS",
    "VALID_TRIGGERS",
]
