"""Nine-class drift detection and response orchestration (batch 3D4).

The detectors are storage-neutral.  Production adapters can feed them rows
from a Doris day window; tests and simulation can feed ordinary sequences or
rows.  PSI and a dependency-free two-sample KS statistic are implemented here
so a detector never silently falls back to an arbitrary SQL/query definition.
Metric names and thresholds live in ``DriftConfig`` and are versioned by
``config_version``; callers should obtain those values from Metric Registry.

``DriftService.detect_and_respond`` makes the response chain explicit:

    Detect -> Alert -> Eval -> Candidate / Retrain

The eval/candidate/retrain callbacks are injected.  This keeps 3D from
inventing a second EvalRegistry or Continuous Training authority while still
making the trigger contract executable now.
"""
from __future__ import annotations

import inspect
import json
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any, Callable, Iterable, Mapping, Sequence

from agent.domain.models import uid


class DriftKind(StrEnum):
    INPUT = "input"
    TASK = "task"
    OUTCOME = "outcome"
    REWARD = "reward"
    MODEL = "model"
    TOOL = "tool"
    RETRIEVAL = "retrieval"
    COST = "cost"
    LATENCY = "latency"


DRIFT_KINDS: tuple[str, ...] = tuple(k.value for k in DriftKind)


class DriftError(ValueError):
    """Invalid drift data or configuration."""


@dataclass(frozen=True)
class DriftConfig:
    """Versioned detector configuration.

    ``method`` is ``psi`` or ``ks``.  ``bins`` is only used by PSI.  A
    min-sample floor prevents a single noisy row from triggering an expensive
    evaluation/retrain cascade.
    """

    kind: str
    metric: str = "value"
    method: str = "psi"
    threshold: float = 0.20
    bins: int = 10
    min_samples: int = 20
    consecutive_windows: int = 1
    config_version: str = "1"

    def __post_init__(self) -> None:
        if self.kind not in DRIFT_KINDS:
            raise DriftError(f"unknown drift kind {self.kind!r}")
        if self.method not in {"psi", "ks"}:
            raise DriftError("drift method must be psi or ks")
        if self.threshold <= 0 or self.bins < 2 or self.min_samples < 1:
            raise DriftError("threshold, bins and min_samples must be positive")
        if self.consecutive_windows < 1:
            raise DriftError("consecutive_windows must be >= 1")


@dataclass(frozen=True)
class DriftResult:
    kind: str
    metric: str
    method: str
    statistic: float
    threshold: float
    drifted: bool
    baseline_count: int
    current_count: int
    config_version: str
    tenant_id: str = ""
    env: str = "prod"
    window: str = ""
    detected_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    metadata: Mapping[str, Any] = field(default_factory=dict)

    @property
    def alert(self) -> bool:
        return self.drifted

    @property
    def detector(self) -> str:
        return self.kind


@dataclass(frozen=True)
class DriftAlert:
    alert_id: str
    result: DriftResult
    status: str = "alerted"
    eval_run_id: str = ""
    candidate_id: str = ""
    retrain_requested: bool = False
    at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


@dataclass(frozen=True)
class DriftResponse:
    result: DriftResult
    alert: DriftAlert | None
    eval_result: Any = None
    candidate_result: Any = None
    retrain_result: Any = None


def _values(data: Iterable[Any], metric: str) -> list[float]:
    values: list[float] = []
    for item in data:
        value = item.get(metric) if isinstance(item, Mapping) else item
        if value is None or isinstance(value, bool):
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            # Categorical dimensions are converted to stable category ids.
            # This permits the same PSI detector to consume model/tool/task
            # categorical windows without silently dropping every row.
            if isinstance(value, str):
                number = float(_category_code(value))
            else:
                continue
        if math.isfinite(number):
            values.append(number)
    return values


def _category_code(value: str) -> int:
    # Deliberately deterministic across processes; Python's hash() is salted.
    code = 0
    for char in value:
        code = (code * 31 + ord(char)) % 2_147_483_647
    return code


def _quantile(values: Sequence[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = (len(ordered) - 1) * q
    lo = int(index)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (index - lo)


def _edges(baseline: Sequence[float], bins: int) -> list[float]:
    edges = [_quantile(baseline, i / bins) for i in range(bins + 1)]
    # Constant distributions produce duplicate edges.  Expand them by a tiny
    # deterministic epsilon; this avoids divide-by-zero while keeping all
    # baseline samples in one sensible bin.
    if edges[0] == edges[-1]:
        delta = max(abs(edges[0]) * 1e-6, 1e-6)
        return [edges[0] - delta + (2 * delta * i / bins)
                for i in range(bins + 1)]
    for i in range(1, len(edges)):
        if edges[i] <= edges[i - 1]:
            edges[i] = edges[i - 1] + max(abs(edges[i - 1]) * 1e-12, 1e-12)
    return edges


def _histogram(values: Sequence[float], edges: Sequence[float]) -> list[int]:
    counts = [0] * (len(edges) - 1)
    for value in values:
        idx = len(counts) - 1
        for i in range(len(edges) - 1):
            if value < edges[i + 1]:
                idx = i
                break
        counts[idx] += 1
    return counts


def population_stability_index(baseline: Sequence[float], current: Sequence[float],
                               *, bins: int = 10, epsilon: float = 1e-6) -> float:
    """Calculate PSI using baseline quantile bins.

    PSI is ``sum((actual - expected) * ln(actual / expected))``.  The epsilon
    floor handles empty bins and gives finite, explainable values.
    """
    if not baseline or not current:
        raise DriftError("PSI requires non-empty baseline and current windows")
    edges = _edges(baseline, bins)
    expected_counts = _histogram(baseline, edges)
    actual_counts = _histogram(current, edges)
    expected_total = float(len(baseline))
    actual_total = float(len(current))
    total = 0.0
    for expected, actual in zip(expected_counts, actual_counts):
        e = max(expected / expected_total, epsilon)
        a = max(actual / actual_total, epsilon)
        total += (a - e) * math.log(a / e)
    return float(total)


def kolmogorov_smirnov_statistic(baseline: Sequence[float],
                                 current: Sequence[float]) -> float:
    """Return the two-sample KS D statistic without requiring SciPy."""
    if not baseline or not current:
        raise DriftError("KS requires non-empty baseline and current windows")
    a, b = sorted(baseline), sorted(current)
    i = j = 0
    d = 0.0
    while i < len(a) or j < len(b):
        point = min(a[i] if i < len(a) else math.inf,
                    b[j] if j < len(b) else math.inf)
        while i < len(a) and a[i] <= point:
            i += 1
        while j < len(b) and b[j] <= point:
            j += 1
        d = max(d, abs(i / len(a) - j / len(b)))
    return float(d)


DEFAULT_CONFIGS: dict[str, DriftConfig] = {
    kind: DriftConfig(kind=kind, method=("ks" if kind in {
        DriftKind.INPUT, DriftKind.TASK, DriftKind.MODEL, DriftKind.TOOL,
        DriftKind.RETRIEVAL} else "psi"),
                      metric="value", threshold=(0.10 if kind in {
                          DriftKind.INPUT, DriftKind.TASK, DriftKind.MODEL,
                          DriftKind.TOOL, DriftKind.RETRIEVAL} else 0.20))
    for kind in DRIFT_KINDS
}


class DriftConfigRegistry:
    """Append-only configuration versions for the nine detectors.

    A threshold change is a new version, never an in-place mutation.  This is
    intentionally tiny because Metric Registry remains the metric authority;
    it only supplies the versioned detector-policy contract.
    """

    def __init__(self, configs: Mapping[str, DriftConfig] | None = None) -> None:
        self._versions: dict[tuple[str, str], DriftConfig] = {}
        self._active: dict[str, str] = {}
        for config in (configs or {}).values():
            self.register(config)

    def register(self, config: DriftConfig, *, activate: bool = True) -> DriftConfig:
        key = (config.kind, config.config_version)
        existing = self._versions.get(key)
        if existing is not None and existing != config:
            raise DriftError("drift config versions are immutable")
        self._versions[key] = config
        if activate:
            self._active[config.kind] = config.config_version
        return existing or config

    def get(self, kind: str | DriftKind, version: str | None = None) -> DriftConfig:
        key_kind = kind.value if isinstance(kind, DriftKind) else str(kind)
        key_version = version or self._active.get(key_kind)
        if key_version is None:
            raise DriftError(f"no active config for drift kind {key_kind!r}")
        try:
            return self._versions[(key_kind, key_version)]
        except KeyError as exc:
            raise DriftError(f"unknown drift config {key_kind}:{key_version}") from exc

    def versions(self, kind: str | DriftKind) -> tuple[DriftConfig, ...]:
        key_kind = kind.value if isinstance(kind, DriftKind) else str(kind)
        return tuple(config for (item, _), config in self._versions.items()
                     if item == key_kind)


class DriftDetector:
    """Registry-backed detector for all nine frozen drift classes."""

    def __init__(self, configs: Mapping[str, DriftConfig] | None = None) -> None:
        supplied = dict(configs or {})
        self.config_registry = DriftConfigRegistry(DEFAULT_CONFIGS)
        self.configs = {kind: self.config_registry.get(kind)
                        for kind in DRIFT_KINDS}
        for kind, config in supplied.items():
            if kind != config.kind:
                raise DriftError("config key and config.kind must match")
            self.config_registry.register(config)
            self.configs[kind] = config

    def detect(self, kind: str | DriftKind, baseline: Iterable[Any],
               current: Iterable[Any], *, config: DriftConfig | None = None,
               tenant_id: str = "", env: str = "prod", window: str = "",
               metadata: Mapping[str, Any] | None = None) -> DriftResult:
        kind_value = kind.value if isinstance(kind, DriftKind) else str(kind)
        if kind_value not in DRIFT_KINDS:
            raise DriftError(f"unknown drift kind {kind_value!r}")
        cfg = config or self.configs[kind_value]
        if cfg.kind != kind_value:
            raise DriftError("config kind does not match detector kind")
        _check_env(env)
        base = _values(baseline, cfg.metric)
        now = _values(current, cfg.metric)
        if len(base) < cfg.min_samples or len(now) < cfg.min_samples:
            return DriftResult(kind=kind_value, metric=cfg.metric,
                               method=cfg.method, statistic=0.0,
                               threshold=cfg.threshold, drifted=False,
                               baseline_count=len(base), current_count=len(now),
                               config_version=cfg.config_version,
                               tenant_id=tenant_id, env=env, window=window,
                               metadata={**(metadata or {}),
                                         "insufficient_samples": True,
                                         "min_samples": cfg.min_samples})
        if cfg.method == "psi":
            statistic = population_stability_index(base, now, bins=cfg.bins)
        else:
            statistic = kolmogorov_smirnov_statistic(base, now)
        return DriftResult(kind=kind_value, metric=cfg.metric,
                           method=cfg.method, statistic=statistic,
                           threshold=cfg.threshold, drifted=statistic >= cfg.threshold,
                           baseline_count=len(base), current_count=len(now),
                           config_version=cfg.config_version,
                           tenant_id=tenant_id, env=env, window=window,
                           metadata=dict(metadata or {}))


def _check_env(env: str) -> None:
    if env not in {"prod", "sim"}:
        raise DriftError(f"unknown env {env!r}; expected prod or sim")


class DriftService:
    """Run detectors and connect drift alerts to Eval/optimizer callbacks."""

    def __init__(self, detector: DriftDetector | None = None, *,
                 event_sink: Any = None) -> None:
        self.detector = detector or DriftDetector()
        self.event_sink = event_sink
        self.alerts: list[DriftAlert] = []
        self.events: list[dict[str, Any]] = []

    def detect(self, kind: str | DriftKind, baseline: Iterable[Any],
               current: Iterable[Any], **kwargs: Any) -> DriftResult:
        return self.detector.detect(kind, baseline, current, **kwargs)

    async def detect_and_respond(
            self, kind: str | DriftKind, baseline: Iterable[Any],
            current: Iterable[Any], *, tenant_id: str = "", env: str = "prod",
            suite_key: str = "", window: str = "",
            config: DriftConfig | None = None,
            eval_runner: Callable[..., Any] | None = None,
            candidate_builder: Callable[..., Any] | None = None,
            retrain_trigger: Callable[..., Any] | None = None,
            metadata: Mapping[str, Any] | None = None,
            session: Any = None) -> DriftResponse:
        result = self.detect(kind, baseline, current, config=config,
                             tenant_id=tenant_id, env=env, window=window,
                             metadata=metadata)
        if not result.drifted:
            return DriftResponse(result=result, alert=None)
        alert = DriftAlert(alert_id=uid(), result=result)
        self.alerts.append(alert)
        await self._emit(_drift_event("drift.detected", alert,
                                      suite_key=suite_key), session=session)
        # Detection is the immutable measurement; alert is the actionable
        # domain event consumed by continuous-eval/training subscribers.
        await self._emit(_drift_event("drift.alert", alert,
                                      suite_key=suite_key), session=session)
        # Evaluating the mapped suite is mandatory for a drift alert.  If no
        # adapter exists yet, the alert remains explicit rather than pretending
        # that the response chain completed.
        eval_result = None
        if eval_runner is not None:
            eval_result = await _invoke(eval_runner, result=result,
                                        alert=alert, suite_key=suite_key)
            alert = _replace_alert(alert, eval_run_id=_id_from(eval_result))
            await self._emit(_drift_event("drift.eval_requested", alert,
                                          suite_key=suite_key), session=session)
        candidate_result = None
        if candidate_builder is not None:
            candidate_result = await _invoke(candidate_builder, result=result,
                                             alert=alert, eval_result=eval_result)
            alert = _replace_alert(alert,
                                   candidate_id=_id_from(candidate_result))
            await self._emit(_drift_event("drift.candidate_requested", alert,
                                          suite_key=suite_key), session=session)
        retrain_result = None
        if retrain_trigger is not None and _should_retrain(result, eval_result):
            retrain_result = await _invoke(retrain_trigger, result=result,
                                           alert=alert, eval_result=eval_result)
            alert = _replace_alert(alert, retrain_requested=True)
            await self._emit(_drift_event("drift.retrain_requested", alert,
                                          suite_key=suite_key), session=session)
        # Keep the final state in the in-memory audit list, preserving the
        # original alert order while making response fields queryable.
        self.alerts[-1] = alert
        return DriftResponse(result=result, alert=alert,
                             eval_result=eval_result,
                             candidate_result=candidate_result,
                             retrain_result=retrain_result)

    async def _emit(self, event: dict[str, Any], *, session: Any = None) -> None:
        self.events.append(event)
        if session is not None:
            from agent.intelligence.operations import _append_outbox
            _append_outbox(session, event)
        if self.event_sink is None:
            return
        result = self.event_sink(event)
        if inspect.isawaitable(result):
            await result


def detect_drift(kind: str | DriftKind, baseline: Iterable[Any],
                 current: Iterable[Any], **kwargs: Any) -> DriftResult:
    """One-shot detector helper for Doris-window jobs."""
    return DriftDetector().detect(kind, baseline, current, **kwargs)

def _replace_alert(alert: DriftAlert, **changes: Any) -> DriftAlert:
    values = {"alert_id": alert.alert_id, "result": alert.result,
              "status": alert.status, "eval_run_id": alert.eval_run_id,
              "candidate_id": alert.candidate_id,
              "retrain_requested": alert.retrain_requested, "at": alert.at}
    values.update(changes)
    return DriftAlert(**values)


def _id_from(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, Mapping):
        for key in ("id", "run_id", "candidate_id", "job_id"):
            if value.get(key):
                return str(value[key])
    for key in ("id", "run_id", "candidate_id", "job_id"):
        if getattr(value, key, None):
            return str(getattr(value, key))
    return ""


async def _invoke(callback: Callable[..., Any], **kwargs: Any) -> Any:
    """Invoke adapters with either the documented kwargs or a narrow callback.

    Integrations commonly expose ``eval(result)`` while orchestration tests use
    ``eval(result=..., alert=...)``.  Filtering only when the callback does not
    accept ``**kwargs`` keeps both forms compatible without catching a genuine
    TypeError raised *inside* an adapter.
    """
    try:
        signature = inspect.signature(callback)
    except (TypeError, ValueError):
        # Some callable objects do not expose a signature.  In that case use
        # the broad contract and let adapter exceptions propagate normally.
        value = callback(**kwargs)
    else:
        parameters = signature.parameters.values()
        accepts_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD
                             for p in parameters)
        if accepts_kwargs:
            value = callback(**kwargs)
        else:
            names = {p.name for p in parameters
                     if p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD,
                                   inspect.Parameter.KEYWORD_ONLY)}
            selected = {key: value for key, value in kwargs.items()
                        if key in names}
            if selected:
                value = callback(**selected)
            else:
                # One-argument adapters conventionally take the result.
                value = callback(kwargs.get("result"))
    if inspect.isawaitable(value):
        return await value
    return value


def _should_retrain(result: DriftResult, eval_result: Any) -> bool:
    # A failed eval always warrants retrain.  Without an eval adapter, severe
    # model/input/retrieval drift still requests retraining so 3G can consume
    # the trigger later; outcome/reward drift first goes through candidate.
    if eval_result is not None:
        passed = (eval_result.get("passed") if isinstance(eval_result, Mapping)
                  else getattr(eval_result, "passed", None))
        if passed is False:
            return True
    return result.kind in {DriftKind.INPUT, DriftKind.MODEL,
                           DriftKind.RETRIEVAL} and result.statistic >= \
        result.threshold * 2


def _drift_event(event_type: str, alert: DriftAlert, *,
                 suite_key: str = "") -> dict[str, Any]:
    payload = {
        "alert_id": alert.alert_id, "kind": alert.result.kind,
        "metric": alert.result.metric, "method": alert.result.method,
        "statistic": alert.result.statistic, "threshold": alert.result.threshold,
        "config_version": alert.result.config_version,
        "window": alert.result.window, "suite_key": suite_key,
        "eval_run_id": alert.eval_run_id, "candidate_id": alert.candidate_id,
        "retrain_requested": alert.retrain_requested,
    }
    return {
        "event_id": uid(), "schema_version": 1,
        "trace_id": alert.alert_id, "aggregate_type": "drift_alert",
        "aggregate_id": alert.alert_id, "tenant_id": alert.result.tenant_id,
        "event_type": event_type, "occurred_at": alert.at.isoformat(),
        # DOMAIN_EVENT_V1 payload is the JSON string carried by the outbox;
        # keeping this shape here lets the same event be sent to Kafka or
        # persisted directly without a second serialization convention.
        "payload": json.dumps(payload, ensure_ascii=False, default=str),
        "env": alert.result.env,
    }


class _KindDetector:
    kind: str

    def __init__(self, detector: DriftDetector | None = None,
                 config: DriftConfig | None = None) -> None:
        self.detector = detector or DriftDetector(
            {self.kind: config} if config is not None else None)
        self.config = config

    def detect(self, baseline: Iterable[Any], current: Iterable[Any], **kwargs: Any
               ) -> DriftResult:
        return self.detector.detect(self.kind, baseline, current,
                                    config=self.config, **kwargs)


class InputDriftDetector(_KindDetector):
    kind = DriftKind.INPUT.value


class TaskDriftDetector(_KindDetector):
    kind = DriftKind.TASK.value


class OutcomeDriftDetector(_KindDetector):
    kind = DriftKind.OUTCOME.value


class RewardDriftDetector(_KindDetector):
    kind = DriftKind.REWARD.value


class ModelDriftDetector(_KindDetector):
    kind = DriftKind.MODEL.value


class ToolDriftDetector(_KindDetector):
    kind = DriftKind.TOOL.value


class RetrievalDriftDetector(_KindDetector):
    kind = DriftKind.RETRIEVAL.value


class CostDriftDetector(_KindDetector):
    kind = DriftKind.COST.value


class LatencyDriftDetector(_KindDetector):
    kind = DriftKind.LATENCY.value


__all__ = [
    "DriftKind", "DRIFT_KINDS", "DriftError", "DriftConfig", "DriftResult",
    "DriftAlert", "DriftResponse", "DriftDetector", "DriftService",
    "DriftConfigRegistry",
    "detect_drift",
    "DEFAULT_CONFIGS", "population_stability_index",
    "kolmogorov_smirnov_statistic", "InputDriftDetector", "TaskDriftDetector",
    "OutcomeDriftDetector", "RewardDriftDetector", "ModelDriftDetector",
    "ToolDriftDetector", "RetrievalDriftDetector", "CostDriftDetector",
    "LatencyDriftDetector",
]
