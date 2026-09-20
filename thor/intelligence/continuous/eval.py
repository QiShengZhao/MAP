"""Suite-scoped continuous evaluation trigger orchestration (3G0-1).

This is deliberately a thin coordinator around the existing EvalRegistry and
regression authorities.  A scheduler or the 3D drift response path supplies a
validated :class:`TriggerEvent`; an injected runner produces an evaluation
result; an injected baseline repository owns regression comparison and
baseline persistence; and an injected alert sink receives regression alerts.

No scheduler, database, Doris/Redis client, or alert transport is created here.
The module is therefore usable in local tests while preserving the authority
boundaries of 3B/3D.  An evaluation failure, unavailable baseline, malformed
adapter output, or alert failure is fail-closed and never updates the
regression baseline.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from numbers import Real
from typing import Any, Awaitable, Callable, Mapping, Protocol


VALID_TRIGGERS = frozenset({"scheduled", "drift"})
VALID_ENVS = frozenset({"sim", "prod"})
VALID_REGRESSION_STATUSES = frozenset({
    "regressed", "no_regression", "insufficient_baseline",
})


class ContinuousEvalError(ValueError):
    """Invalid trigger or adapter result; never silently ignored."""


def _required_text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ContinuousEvalError(f"{name} is required")
    return value.strip()


def _finite(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ContinuousEvalError(f"{name} must be a finite number")
    result = float(value)
    if not math.isfinite(result):
        raise ContinuousEvalError(f"{name} must be a finite number")
    return result


def _utc(value: datetime | None) -> datetime:
    value = value or datetime.now(timezone.utc)
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _jsonable(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in sorted(
            value.items(), key=lambda pair: str(pair[0]))}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(
        _jsonable(value), sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class TriggerEvent:
    """A scheduler or drift detector request for one suite version."""

    event_id: str
    tenant_id: str
    env: str
    suite_key: str
    suite_version: int
    trigger: str
    occurred_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    drift_kind: str = ""
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for value, name in ((self.event_id, "event_id"),
                            (self.tenant_id, "tenant_id"),
                            (self.suite_key, "suite_key")):
            _required_text(value, name)
        if self.env not in VALID_ENVS:
            raise ContinuousEvalError(f"unsupported env: {self.env!r}")
        if self.trigger not in VALID_TRIGGERS:
            raise ContinuousEvalError(f"unknown trigger: {self.trigger!r}")
        if (isinstance(self.suite_version, bool) or
                not isinstance(self.suite_version, int) or self.suite_version < 1):
            raise ContinuousEvalError("suite_version must be a positive integer")
        if self.trigger == "drift":
            _required_text(self.drift_kind, "drift_kind")
        if not isinstance(self.metadata, Mapping):
            raise ContinuousEvalError("trigger metadata must be an object")
        if not isinstance(self.occurred_at, datetime):
            raise ContinuousEvalError("occurred_at must be a datetime")
        object.__setattr__(self, "occurred_at", _utc(self.occurred_at))

    @property
    def scope(self) -> tuple[str, str, str, int]:
        return self.tenant_id, self.env, self.suite_key, self.suite_version

    @property
    def dedupe_scope(self) -> tuple[str, str, str, int, str, str]:
        # event_id stays in lineage/run identity, not in the storm window:
        # producers can emit a fresh id for every tick of the same trigger.
        drift_kind = self.drift_kind if self.trigger == "drift" else ""
        return (*self.scope, self.trigger, drift_kind)

    def as_lineage(self) -> dict[str, Any]:
        lineage = {
            "trigger_event_id": self.event_id,
            "tenant_id": self.tenant_id,
            "env": self.env,
            "suite_key": self.suite_key,
            "suite_version": self.suite_version,
            "trigger": self.trigger,
            "drift_kind": self.drift_kind,
            "occurred_at": self.occurred_at.isoformat(),
        }
        # The event-trigger adapter only supplies these fixed, secret-free
        # labels.  Preserve them through registry evidence so a persisted run
        # can answer why it was requested without copying arbitrary metadata.
        for key in (
            "trigger_source", "trigger_version", "trigger_schema_version",
            "trigger_trace_id", "trigger_aggregate_type",
            "trigger_aggregate_id", "trigger_envelope_fingerprint",
        ):
            value = self.metadata.get(key)
            if isinstance(value, str) and value.strip():
                lineage[key] = value.strip()
        return lineage


@dataclass(frozen=True)
class EvaluationOutput:
    """Normalized runner output; metrics/evidence remain runner-owned."""

    score: float
    passed: bool
    sample_count: int
    metrics: Mapping[str, Any] = field(default_factory=dict)
    evidence: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _finite(self.score, "evaluation score")
        if not isinstance(self.passed, bool):
            raise ContinuousEvalError("evaluation passed must be boolean")
        if (isinstance(self.sample_count, bool) or
                not isinstance(self.sample_count, int) or self.sample_count < 1):
            raise ContinuousEvalError("evaluation sample_count must be positive")
        if not isinstance(self.metrics, Mapping) or not isinstance(self.evidence, Mapping):
            raise ContinuousEvalError("evaluation metrics/evidence must be objects")


@dataclass(frozen=True)
class BaselineDecision:
    """Result of the existing regression-baseline authority."""

    status: str
    baseline_count: int = 0
    baseline_score: float | None = None
    detail: str = ""
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.status not in VALID_REGRESSION_STATUSES:
            raise ContinuousEvalError(
                f"unknown regression status: {self.status!r}")
        if (isinstance(self.baseline_count, bool) or
                not isinstance(self.baseline_count, int) or self.baseline_count < 0):
            raise ContinuousEvalError("baseline_count must be a non-negative integer")
        if self.baseline_score is not None:
            _finite(self.baseline_score, "baseline_score")
        if not isinstance(self.metadata, Mapping):
            raise ContinuousEvalError("baseline metadata must be an object")


class EvalRunner(Protocol):
    def __call__(self, event: TriggerEvent) -> EvaluationOutput | Mapping[str, Any] | Awaitable[Any]: ...


class BaselineRepository(Protocol):
    def compare(
        self, *, event: TriggerEvent, run: "EvalRun", result: EvaluationOutput,
    ) -> BaselineDecision | Mapping[str, Any] | Awaitable[Any]: ...

    def record(
        self, *, event: TriggerEvent, run: "EvalRun", result: EvaluationOutput,
        decision: BaselineDecision,
    ) -> Any: ...


class AlertSink(Protocol):
    def __call__(self, alert: "AlertEvent") -> Any: ...


@dataclass(frozen=True)
class EvalRun:
    run_id: str
    run_key: str
    tenant_id: str
    env: str
    suite_key: str
    suite_version: int
    trigger: str
    trigger_event_id: str
    started_at: datetime
    lineage: Mapping[str, Any]


@dataclass(frozen=True)
class EvalResult:
    run_id: str
    tenant_id: str
    env: str
    suite_key: str
    suite_version: int
    score: float
    passed: bool
    sample_count: int
    status: str
    metrics: Mapping[str, Any]
    evidence: Mapping[str, Any]
    lineage: Mapping[str, Any]


@dataclass(frozen=True)
class AlertEvent:
    alert_id: str
    run_id: str
    tenant_id: str
    env: str
    suite_key: str
    suite_version: int
    trigger: str
    reason: str
    decision: BaselineDecision | None
    lineage: Mapping[str, Any]
    kind: str = "regression"


@dataclass(frozen=True)
class ContinuousEvalReport:
    run: EvalRun | None
    result: EvalResult | None
    baseline: BaselineDecision | None
    alert: AlertEvent | None
    status: str
    deduplicated: bool = False
    error: str | None = None

    @property
    def fail_closed(self) -> bool:
        return self.status != "no_regression"

    @property
    def approved(self) -> bool:
        return self.status == "no_regression"

    def as_dict(self) -> dict[str, Any]:
        return {
            "run": _jsonable(self.run.__dict__) if self.run else None,
            "result": _jsonable(self.result.__dict__) if self.result else None,
            "baseline": _jsonable(self.baseline.__dict__) if self.baseline else None,
            "alert": _jsonable(self.alert.__dict__) if self.alert else None,
            "status": self.status, "deduplicated": self.deduplicated,
            "error": self.error,
        }


def _normalize_output(value: Any) -> EvaluationOutput:
    if isinstance(value, EvaluationOutput):
        return value
    if not isinstance(value, Mapping):
        raise ContinuousEvalError("eval runner must return EvaluationOutput or mapping")
    try:
        return EvaluationOutput(
            score=value["score"], passed=value["passed"],
            sample_count=value.get("sample_count", value.get("n", 0)),
            metrics=value.get("metrics", {}), evidence=value.get("evidence", {}))
    except (KeyError, TypeError, ValueError) as exc:
        raise ContinuousEvalError("malformed eval runner result") from exc


def _normalize_decision(value: Any) -> BaselineDecision:
    if isinstance(value, BaselineDecision):
        return value
    if not isinstance(value, Mapping):
        raise ContinuousEvalError("baseline repository must return BaselineDecision or mapping")
    try:
        return BaselineDecision(
            status=value["status"], baseline_count=value.get("baseline_count", 0),
            baseline_score=value.get("baseline_score"), detail=value.get("detail", ""),
            metadata=value.get("metadata", {}))
    except (KeyError, TypeError, ValueError) as exc:
        raise ContinuousEvalError("malformed baseline decision") from exc


async def _invoke(fn: Callable[..., Any], *, event: TriggerEvent,
                  run: EvalRun | None = None, result: EvaluationOutput | None = None,
                  decision: BaselineDecision | None = None,
                  alert: AlertEvent | None = None) -> Any:
    """Call small sync/async adapters without imposing a framework signature."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        params = {}
    values = {"event": event, "run": run, "result": result,
              "decision": decision, "alert": alert}
    if any(param.kind == inspect.Parameter.VAR_KEYWORD
           for param in params.values()):
        value = fn(**values)
    elif params:
        kwargs = {name: values[name] for name in values if name in params}
        if kwargs:
            value = fn(**kwargs)
        else:
            value = fn(event)
    else:
        value = fn(event)
    return await value if inspect.isawaitable(value) else value


class ContinuousEvalService:
    """Deduplicated suite trigger coordinator with injected authorities."""

    def __init__(self, *, runner: EvalRunner,
                 baseline_repository: BaselineRepository,
                 alert_sink: AlertSink | None = None,
                 dedupe_window: timedelta = timedelta(minutes=15),
                 clock: Callable[[], datetime] | None = None) -> None:
        if not callable(runner):
            raise ContinuousEvalError("runner is required")
        if not callable(getattr(baseline_repository, "compare", None)) or \
                not callable(getattr(baseline_repository, "record", None)):
            raise ContinuousEvalError(
                "baseline_repository.compare and record are required")
        if dedupe_window.total_seconds() < 0:
            raise ContinuousEvalError("dedupe_window cannot be negative")
        if alert_sink is not None and not callable(alert_sink):
            raise ContinuousEvalError("alert_sink must be callable")
        if clock is not None and not callable(clock):
            raise ContinuousEvalError("clock must be callable")
        self.runner = runner
        self.baseline_repository = baseline_repository
        self.alert_sink = alert_sink
        self.dedupe_window = dedupe_window
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self._recent: dict[tuple[str, str, str, int, str, str],
                           tuple[datetime, ContinuousEvalReport]] = {}

    def _now(self) -> datetime:
        return _utc(self.clock())

    @staticmethod
    def _run_identity(event: TriggerEvent) -> tuple[str, str]:
        identity = {"scope": event.scope, "trigger": event.trigger,
                    "event_id": event.event_id,
                    "occurred_at": event.occurred_at.isoformat()}
        digest = _digest(identity)
        return f"continuous:{digest}", f"continuous-eval:{digest}"

    async def handle(self, event: TriggerEvent) -> ContinuousEvalReport:
        if not isinstance(event, TriggerEvent):
            raise ContinuousEvalError("handle requires TriggerEvent")
        now = self._now()
        if event.occurred_at > now + timedelta(minutes=5):
            raise ContinuousEvalError("occurred_at is unreasonably in the future")
        previous = self._recent.get(event.dedupe_scope)
        if previous is not None:
            previous_at, previous_report = previous
            if 0 <= (now - previous_at).total_seconds() <= self.dedupe_window.total_seconds():
                return ContinuousEvalReport(
                    run=previous_report.run, result=previous_report.result,
                    baseline=previous_report.baseline, alert=previous_report.alert,
                    status=previous_report.status, deduplicated=True,
                    error=previous_report.error)

        run_id, run_key = self._run_identity(event)
        run = EvalRun(
            run_id=run_id, run_key=run_key, tenant_id=event.tenant_id,
            env=event.env, suite_key=event.suite_key,
            suite_version=event.suite_version, trigger=event.trigger,
            trigger_event_id=event.event_id, started_at=now,
            lineage=event.as_lineage())
        try:
            output = _normalize_output(await _invoke(self.runner, event=event))
        except Exception:
            report = ContinuousEvalReport(
                run=run, result=None, baseline=None, alert=None,
                status="failed", error="runner_failed")
            self._recent[event.dedupe_scope] = (now, report)
            return report
        result = EvalResult(
            run_id=run.run_id, tenant_id=event.tenant_id, env=event.env,
            suite_key=event.suite_key, suite_version=event.suite_version,
            score=output.score, passed=output.passed,
            sample_count=output.sample_count, status="completed",
            metrics=dict(output.metrics), evidence=dict(output.evidence),
            lineage={**event.as_lineage(), "run_id": run.run_id})
        # A failed suite result is recorded as a result but cannot become a
        # a regression baseline. It emits a structured failure alert.
        if not output.passed:
            alert = AlertEvent(
                alert_id=f"continuous-alert:{_digest((run.run_id, 'eval_failed'))}",
                run_id=run.run_id, tenant_id=event.tenant_id, env=event.env,
                suite_key=event.suite_key, suite_version=event.suite_version,
                trigger=event.trigger, reason="evaluation result failed",
                decision=None, kind="eval_failure",
                lineage={**event.as_lineage(), "run_id": run.run_id})
            if self.alert_sink is None:
                report = ContinuousEvalReport(
                    run=run, result=result, baseline=None, alert=alert,
                    status="alert_failed", error="alert_sink_missing")
            else:
                try:
                    await _invoke(self.alert_sink, event=event, run=run,
                                  result=result, alert=alert)
                except Exception:
                    report = ContinuousEvalReport(
                        run=run, result=result, baseline=None, alert=alert,
                        status="alert_failed", error="alert_sink_failed")
                else:
                    report = ContinuousEvalReport(
                        run=run, result=result, baseline=None, alert=alert,
                        status="eval_failed", error="evaluation_result_failed")
            self._recent[event.dedupe_scope] = (now, report)
            return report
        try:
            decision = _normalize_decision(await _invoke(
                self.baseline_repository.compare, event=event, run=run,
                result=output))
        except Exception as exc:
            report = ContinuousEvalReport(
                run=run, result=result, baseline=None, alert=None,
                status="baseline_unavailable", error="baseline_compare_failed")
            self._recent[event.dedupe_scope] = (now, report)
            return report
        if decision.status == "regressed":
            alert = AlertEvent(
                alert_id=f"continuous-alert:{_digest((run.run_id, decision.__dict__))}",
                run_id=run.run_id, tenant_id=event.tenant_id, env=event.env,
                suite_key=event.suite_key, suite_version=event.suite_version,
                trigger=event.trigger, reason=decision.detail or "regression detected",
                decision=decision, lineage={**event.as_lineage(), "run_id": run.run_id})
            if self.alert_sink is None:
                report = ContinuousEvalReport(
                    run=run, result=result, baseline=decision, alert=alert,
                    status="alert_failed", error="alert_sink_missing")
            else:
                try:
                    await _invoke(self.alert_sink, event=event, run=run,
                                  result=result, decision=decision, alert=alert)
                except Exception as exc:
                    report = ContinuousEvalReport(
                        run=run, result=result, baseline=decision, alert=alert,
                        status="alert_failed", error="alert_sink_failed")
                else:
                    report = ContinuousEvalReport(
                        run=run, result=result, baseline=decision, alert=alert,
                        status="regressed")
            self._recent[event.dedupe_scope] = (now, report)
            return report
        try:
            await _invoke(self.baseline_repository.record, event=event, run=run,
                          result=output, decision=decision)
        except Exception as exc:
            report = ContinuousEvalReport(
                run=run, result=result, baseline=decision, alert=None,
                status="baseline_write_failed", error="baseline_write_failed")
            self._recent[event.dedupe_scope] = (now, report)
            return report
        report = ContinuousEvalReport(
            run=run, result=result, baseline=decision, alert=None,
            status=decision.status)
        self._recent[event.dedupe_scope] = (now, report)
        return report

    async def run(self, event: TriggerEvent) -> ContinuousEvalReport:
        """Alias for schedulers that name one trigger execution ``run``."""
        return await self.handle(event)


__all__ = [
    "AlertEvent", "BaselineDecision", "BaselineRepository",
    "ContinuousEvalError", "ContinuousEvalReport", "ContinuousEvalService",
    "EvalResult", "EvalRun", "EvaluationOutput", "EvalRunner", "TriggerEvent",
]
