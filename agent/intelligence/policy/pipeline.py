"""Offline contextual-policy narrow path (3F1-1/3F3-1).

This module is deliberately an *artifact* pipeline.  It replays logged events,
updates an injected :class:`ContextualBandit`, evaluates a candidate and the
incumbent with OPE, and hands the resulting ``OptimizationCandidate`` to
injected gate and shadow adapters.  It never calls a router or changes a live
serving route.

The adapters are kept at the boundary so that the policy package has no
database, network, or experiment-service dependency.  Missing evidence,
insufficient data, an absent gate, or a rejected gate all stop the path before
the shadow adapter is called (fail closed).
"""
from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import math
import os
from dataclasses import dataclass, replace
from numbers import Real
from typing import Any, Callable, Iterable, Mapping, Protocol

from agent.engine.eval.change_gate import ChangeGateReport
from agent.intelligence.policy.bandit import (
    BanditDecision, ContextualBandit, FeatureAdapterError,
    FeatureDataQualityError,
)
from agent.intelligence.policy.ope import (
    LoggedBanditEvent, OPEError, OPEReport, OffPolicyEvaluator,
)


class PolicyPipelineError(ValueError):
    """Malformed replay input or an adapter contract violation."""


class PipelineDataInsufficient(PolicyPipelineError):
    """The replay window cannot support a safe policy comparison."""


class PipelineConflict(PolicyPipelineError):
    """An idempotency key was reused for different evidence."""


class GateAdapter(Protocol):
    def __call__(self, candidate: Any) -> Any: ...


class ShadowAdapter(Protocol):
    def __call__(self, *, candidate: Any, events: tuple[Any, ...],
                 report: "PipelineReport") -> Any: ...


_METRICS = ("reward", "safety", "cost", "latency")
_MISSING = object()
_SENSITIVE_KEYS = frozenset({
    "secret", "secret_ref", "token", "password", "credential", "api_key",
    "authorization", "access_key", "private_key",
})


def _finite(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise PolicyPipelineError(f"{name} must be a finite number")
    value = float(value)
    if not math.isfinite(value):
        raise PolicyPipelineError(f"{name} must be a finite number")
    return value


def _get(row: Any, name: str, default: Any = _MISSING) -> Any:
    if isinstance(row, Mapping):
        value = row.get(name, default)
        if value is not _MISSING:
            return value
        metrics = row.get("metrics")
        if isinstance(metrics, Mapping) and name in metrics:
            return metrics[name]
        return default
    value = getattr(row, name, default)
    if value is not _MISSING:
        return value
    metrics = getattr(row, "metrics", None)
    return metrics.get(name, default) if isinstance(metrics, Mapping) else default


def _jsonable(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(k): _jsonable(v) for k, v in sorted(value.items(),
                                                        key=lambda item: str(item[0]))}
    if isinstance(value, (tuple, list)):
        return [_jsonable(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _public_jsonable(value: Any) -> Any:
    """Return bounded adapter evidence without credential-bearing fields."""
    if isinstance(value, Mapping):
        result = {}
        for key, item in value.items():
            name = str(key)
            if name.lower() in _SENSITIVE_KEYS or any(
                    marker in name.lower() for marker in ("token", "password", "credential")):
                result[name] = "[REDACTED]"
            else:
                result[name] = _public_jsonable(item)
        return result
    if isinstance(value, (tuple, list)):
        return [_public_jsonable(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _env_flag(name: str, value: Any = None) -> bool:
    """Parse a strict boolean feature flag; unset means disabled."""
    if value is None:
        value = os.getenv(name, "false")
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"", "0", "false", "no", "off"}:
            return False
    raise PolicyPipelineError(f"{name} must be a boolean")


def _probability(policy: Any, event: LoggedBanditEvent) -> float:
    """Match OPE's target-policy contract without reaching into its internals."""
    if isinstance(policy, Mapping):
        result = policy.get(event.action, 0.0)
    elif hasattr(policy, "probability"):
        result = policy.probability(event.context, event.action)
    elif callable(policy):
        result = policy(event.context)
    else:
        raise PolicyPipelineError("policy must be callable, mapping, or probability provider")
    if isinstance(result, Mapping):
        result = result.get(event.action, 0.0)
    elif isinstance(result, str):
        result = 1.0 if result == event.action else 0.0
    return max(0.0, min(1.0, _finite(result, "target action probability")))


def _ci(values: Iterable[float], estimate: float) -> tuple[float, float]:
    values = tuple(float(value) for value in values)
    if len(values) < 2:
        return (float(estimate), float(estimate))
    mean = sum(values) / len(values)
    variance = sum((value - mean) ** 2 for value in values) / (len(values) - 1)
    margin = 1.96 * math.sqrt(variance / len(values))
    return (float(estimate - margin), float(estimate + margin))


@dataclass(frozen=True)
class MetricComparison:
    metric: str
    candidate: float
    incumbent: float
    candidate_confidence: tuple[float, float]
    incumbent_confidence: tuple[float, float]
    sample_count: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "candidate": self.candidate,
            "incumbent": self.incumbent,
            "candidate_confidence": list(self.candidate_confidence),
            "incumbent_confidence": list(self.incumbent_confidence),
            "confidence": {"candidate": list(self.candidate_confidence),
                           "incumbent": list(self.incumbent_confidence)},
            "sample_count": self.sample_count,
        }


@dataclass(frozen=True)
class FallbackReport:
    """Safe, scope-bound description of an incumbent fallback decision."""

    tenant_id: str
    env: str
    action: str
    action_space: tuple[str, ...]
    policy_version: str
    reason: str
    source: str = "injected_epsilon_greedy_baseline"

    def as_dict(self) -> dict[str, Any]:
        return {
            "tenant_id": self.tenant_id,
            "env": self.env,
            "action": self.action,
            "action_space": list(self.action_space),
            "policy_version": self.policy_version,
            "reason": self.reason,
            "source": self.source,
        }


@dataclass(frozen=True)
class PipelineReport:
    tenant_id: str
    env: str
    idempotency_key: str
    candidate_id: str
    sample_count: int
    minimum_samples: int
    sufficient_data: bool
    gate_passed: bool
    shadow_passed: bool
    blocked_reason: str | None
    metrics: Mapping[str, MetricComparison]
    candidate: Any | None
    gate_report: Any | None
    shadow_report: Any | None
    lineage: Mapping[str, str]
    evidence: Mapping[str, Any]
    serving_started: bool = False
    fallback_report: FallbackReport | None = None

    @property
    def fail_closed(self) -> bool:
        return not self.sufficient_data or not self.gate_passed or not self.shadow_passed

    @property
    def approved(self) -> bool:
        return self.gate_passed and self.shadow_passed and self.sufficient_data

    @property
    def comparison(self) -> Mapping[str, MetricComparison]:
        return self.metrics

    def as_dict(self) -> dict[str, Any]:
        return {
            "tenant_id": self.tenant_id, "env": self.env,
            "idempotency_key": self.idempotency_key,
            "candidate_id": self.candidate_id,
            "sample_count": self.sample_count,
            "minimum_samples": self.minimum_samples,
            "sufficient_data": self.sufficient_data,
            "gate_passed": self.gate_passed,
            "shadow_passed": self.shadow_passed,
            "blocked_reason": self.blocked_reason,
            "metrics": {name: value.as_dict() for name, value in self.metrics.items()},
            "lineage": dict(self.lineage), "evidence": dict(self.evidence),
            "serving_started": self.serving_started,
            "fallback_report": (self.fallback_report.as_dict()
                                 if self.fallback_report is not None else None),
        }


class PolicyPipeline:
    """Replay and gate a contextual policy artifact.

    ``baseline_policy`` is the current epsilon-greedy policy (or an adapter
    exposing the same OPE contract).  ``gate_adapter`` and ``shadow_adapter``
    are intentionally injected: a unit-test or a 3D experiment service can
    provide them without this module making an external call.
    """

    def __init__(self, bandit: ContextualBandit, *,
                 baseline_policy: Any | None = None,
                 gate_adapter: GateAdapter | None = None,
                 shadow_adapter: ShadowAdapter | None = None,
                 minimum_samples: int = 30,
                 estimator: str = "snips",
                 learning_enabled: bool | None = None) -> None:
        if not isinstance(bandit, ContextualBandit):
            raise PolicyPipelineError("bandit must be a ContextualBandit")
        if not isinstance(minimum_samples, int) or minimum_samples < 1:
            raise PolicyPipelineError("minimum_samples must be a positive integer")
        if estimator not in {"ips", "snips"}:
            raise PolicyPipelineError("estimator must be 'ips' or 'snips'")
        self.bandit = bandit
        self.baseline_policy = baseline_policy
        self.gate_adapter = gate_adapter
        self.shadow_adapter = shadow_adapter
        self.minimum_samples = minimum_samples
        self.estimator = estimator
        self.learning_enabled = _env_flag("POLICY_LEARNING_ENABLED", learning_enabled)
        self._runs: dict[tuple[str, str, str], tuple[str, PipelineReport]] = {}

    def _rows(self, events: Iterable[Any]) -> tuple[tuple[Any, LoggedBanditEvent], ...]:
        raw = tuple(events)
        if any(_get(row, "tenant_id", "") != self.bandit.tenant_id or
               _get(row, "env", "") != self.bandit.env for row in raw):
            raise PolicyPipelineError("all replay rows must share tenant_id and env")
        rows: list[tuple[Any, LoggedBanditEvent]] = []
        for row in raw:
            try:
                event = row if isinstance(row, LoggedBanditEvent) else LoggedBanditEvent(
                    tenant_id=str(_get(row, "tenant_id", "")),
                    env=str(_get(row, "env", "")),
                    context=_get(row, "context", {}),
                    action=str(_get(row, "action", "")),
                    reward=_get(row, "reward"),
                    propensity=_get(row, "propensity", _get(row, "behavior_propensity", None)),
                    run_id=str(_get(row, "run_id", "") or ""))
            except (OPEError, TypeError, ValueError) as exc:
                raise PolicyPipelineError(str(exc)) from exc
            rows.append((row, event))
        return tuple(rows)

    def _update_bandit(self, rows: tuple[tuple[Any, LoggedBanditEvent], ...]) -> None:
        """Apply the logged observations to the contextual state offline."""
        for raw, event in rows:
            if event.action not in self.bandit.actions:
                raise PolicyPipelineError(f"unknown action in replay: {event.action!r}")
            features = self.bandit.extract_features(event.context)
            sequence = int(self.bandit.state()["sequence"]) + 1
            decision = BanditDecision(
                tenant_id=self.bandit.tenant_id, env=self.bandit.env,
                policy_version=self.bandit.policy_version, action=event.action,
                propensity=event.propensity, scores={}, features=features,
                explored=False, sequence=sequence)
            self.bandit.update(decision, event.reward, event.context)

    @staticmethod
    def _metric_rows(rows: tuple[tuple[Any, LoggedBanditEvent], ...], metric: str
                     ) -> tuple[LoggedBanditEvent, ...]:
        out: list[LoggedBanditEvent] = []
        for raw, event in rows:
            value = event.reward if metric == "reward" else _get(raw, metric, _MISSING)
            if value is _MISSING:
                aliases = {"safety": "safety_score", "cost": "cost_usd",
                           "latency": "latency_ms"}
                value = _get(raw, aliases.get(metric, metric), _MISSING)
            if value is _MISSING:
                raise PipelineDataInsufficient(f"replay row is missing {metric}")
            out.append(LoggedBanditEvent(
                tenant_id=event.tenant_id, env=event.env, context=event.context,
                action=event.action, reward=_finite(value, metric),
                propensity=event.propensity, run_id=event.run_id))
        return tuple(out)

    def _comparison(self, rows: tuple[tuple[Any, LoggedBanditEvent], ...],
                    candidate_policy: Any, baseline_policy: Any,
                    candidate_id: str) -> tuple[dict[str, MetricComparison], dict[str, OPEReport]]:
        evaluator = OffPolicyEvaluator(
            tenant_id=self.bandit.tenant_id, env=self.bandit.env,
            policy_version=str(self.bandit.policy_version), candidate_id=candidate_id,
            suite_key="policy_pipeline", suite_id="policy_pipeline")
        comparisons: dict[str, MetricComparison] = {}
        reports: dict[str, OPEReport] = {}
        for metric in _METRICS:
            metric_events = self._metric_rows(rows, metric)
            candidate = evaluator.evaluate(metric_events, candidate_policy,
                                           estimator=self.estimator)
            incumbent = evaluator.evaluate(metric_events, baseline_policy,
                                           estimator=self.estimator)
            values = tuple(event.reward for event in metric_events)
            comparisons[metric] = MetricComparison(
                metric=metric, candidate=candidate.estimate,
                incumbent=incumbent.estimate,
                candidate_confidence=_ci(values, candidate.estimate),
                incumbent_confidence=_ci(values, incumbent.estimate),
                sample_count=len(values))
            reports[metric] = candidate
        return comparisons, reports

    def _bandit_policy(self, context: Mapping[str, Any]) -> str:
        """Replay-only target adapter for the current contextual bandit."""
        return self.bandit.select(context).action

    def _fallback(self, context: Mapping[str, Any], reason: str,
                  baseline: Any | None = None) -> FallbackReport:
        """Select one action from the injected incumbent, with hard scope guards."""
        baseline = self.baseline_policy if baseline is None else baseline
        if baseline is None:
            raise PipelineDataInsufficient("baseline epsilon-greedy policy is required")
        def declared(name: str, default: Any) -> Any:
            if isinstance(baseline, Mapping) and name in baseline:
                return baseline[name]
            return getattr(baseline, name, default)
        for attr, expected, label in (("tenant_id", self.bandit.tenant_id, "tenant"),
                                      ("env", self.bandit.env, "environment")):
            actual = declared(attr, _MISSING)
            if actual is _MISSING:
                raise PolicyPipelineError(f"baseline {label} scope metadata is required")
            if actual != expected:
                raise PolicyPipelineError(f"baseline {label} scope mismatch")
        declared_actions = declared("actions", _MISSING)
        if declared_actions is _MISSING:
            raise PolicyPipelineError("baseline action space metadata is required")
        try:
            declared_actions = tuple(str(action) for action in declared_actions)
        except TypeError as exc:
            raise PolicyPipelineError("baseline action space is invalid") from exc
        if set(declared_actions) != set(self.bandit.actions):
            raise PolicyPipelineError("baseline action space mismatch")

        try:
            if hasattr(baseline, "select") and callable(baseline.select):
                selected = baseline.select(context)
                action = getattr(selected, "action", selected)
            elif callable(baseline):
                selected = baseline(context)
                if isinstance(selected, Mapping):
                    allowed = {action: _finite(selected[action], "baseline score")
                               for action in self.bandit.actions if action in selected}
                    if not allowed:
                        raise PolicyPipelineError("baseline returned no allowed action")
                    action = min(allowed, key=lambda name: (-allowed[name], name))
                else:
                    action = getattr(selected, "action", selected)
            elif isinstance(baseline, Mapping):
                allowed = {action: _finite(baseline[action], "baseline score")
                           for action in self.bandit.actions if action in baseline}
                if not allowed:
                    raise PolicyPipelineError("baseline returned no allowed action")
                action = min(allowed, key=lambda name: (-allowed[name], name))
            else:
                raise PolicyPipelineError("baseline policy is not callable")
        except (FeatureAdapterError, FeatureDataQualityError):
            raise PolicyPipelineError("baseline fallback feature extraction failed") from None
        except PolicyPipelineError:
            raise
        except Exception as exc:
            # Never propagate an adapter's raw exception (it may contain input
            # data or credentials) into a report or API response.
            raise PolicyPipelineError("baseline fallback failed") from exc
        if not isinstance(action, str) or action not in self.bandit.actions:
            raise PolicyPipelineError("baseline action is not allowed")
        return FallbackReport(
            tenant_id=self.bandit.tenant_id, env=self.bandit.env,
            action=action, action_space=self.bandit.actions,
            policy_version=str(declared("policy_version", self.bandit.policy_version)),
            reason=reason)

    def _fallback_report(self, *, key: str, fingerprint: str,
                         lineage: Mapping[str, str], sample_count: int,
                         fallback: FallbackReport) -> PipelineReport:
        evidence = {"replay_fingerprint": fingerprint,
                    "learning_enabled": True,
                    "fallback": fallback.as_dict()}
        return PipelineReport(
            tenant_id=self.bandit.tenant_id, env=self.bandit.env,
            idempotency_key=key, candidate_id="", sample_count=sample_count,
            minimum_samples=self.minimum_samples, sufficient_data=False,
            gate_passed=False, shadow_passed=False,
            blocked_reason="feature_adapter_fallback", metrics={}, candidate=None,
            gate_report=None, shadow_report=None, lineage=lineage,
            evidence=evidence, fallback_report=fallback)

    @staticmethod
    async def _invoke(adapter: Any, *, candidate: Any,
                      events: tuple[Any, ...], report: PipelineReport) -> Any:
        if adapter is None:
            return None
        # A precomputed gate report is useful for callers that already ran the
        # shared gate in a surrounding orchestration transaction.
        if isinstance(adapter, (ChangeGateReport, Mapping)):
            return adapter
        fn = getattr(adapter, "evaluate", adapter)
        if not callable(fn):
            raise PolicyPipelineError("pipeline adapter must be callable or expose evaluate")
        # Keep compatibility with small one-argument test adapters while the
        # keyword form is the richer 3D contract.
        try:
            params = inspect.signature(fn).parameters
        except (TypeError, ValueError):
            params = {}
        try:
            if any(param.kind == inspect.Parameter.VAR_KEYWORD
                   for param in params.values()):
                result = fn(candidate=candidate, events=events, report=report)
            elif "events" in params or "report" in params:
                kwargs = {name: value for name, value in {
                    "candidate": candidate, "events": events, "report": report}.items()
                    if name in params}
                result = fn(**kwargs)
            else:
                result = fn(candidate)
            if inspect.isawaitable(result):
                return await result
            return result
        except PolicyPipelineError:
            raise
        except Exception as exc:
            # Adapter exceptions can contain request payloads or credentials;
            # expose only a stable contract error to callers and reports.
            raise PolicyPipelineError("pipeline adapter failed") from exc

    @staticmethod
    def _gate_ok(value: Any) -> bool:
        if isinstance(value, ChangeGateReport):
            return value.approved
        if isinstance(value, Mapping):
            return bool(value.get("approved", value.get("gate_passed", False)))
        return bool(getattr(value, "approved", getattr(value, "gate_passed", False)))

    @staticmethod
    def _shadow_ok(value: Any) -> bool:
        if isinstance(value, Mapping):
            return bool(value.get("passed", value.get("ok", value.get("shadow_passed", False))))
        return bool(getattr(value, "passed", getattr(value, "ok", getattr(value, "shadow_passed", False))))

    @staticmethod
    def _adapter_evidence(value: Any) -> Any:
        if isinstance(value, Mapping):
            return _public_jsonable(value)
        if isinstance(value, ChangeGateReport):
            return _public_jsonable({"approved": value.approved, "reason": value.reason,
                                     "target": value.descriptor.target})
        if value is None:
            return None
        return _public_jsonable({name: getattr(value, name) for name in
                                 ("approved", "passed", "ok", "reason", "sample_count")
                                 if hasattr(value, name)})

    def _fingerprint(self, rows: tuple[tuple[Any, LoggedBanditEvent], ...],
                     key: str) -> str:
        payload = {"tenant_id": self.bandit.tenant_id, "env": self.bandit.env,
                   "key": key, "policy_version": self.bandit.policy_version,
                   "events": [_jsonable(raw) for raw, _ in rows]}
        return hashlib.sha256(json.dumps(payload, sort_keys=True,
                                         separators=(",", ":")).encode()).hexdigest()

    async def run(self, events: Iterable[Any], *, idempotency_key: str,
                  candidate_policy: Any | None = None,
                  baseline_policy: Any | None = None) -> PipelineReport:
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise PolicyPipelineError("idempotency_key is required")
        key = idempotency_key.strip()
        rows = self._rows(events)
        fingerprint = self._fingerprint(rows, key)
        cache_key = (self.bandit.tenant_id, self.bandit.env, key)
        previous = self._runs.get(cache_key)
        if previous is not None:
            if previous[0] != fingerprint:
                raise PipelineConflict("idempotency key reused for different replay evidence")
            return previous[1]
        lineage_id = hashlib.sha256(
            f"{self.bandit.tenant_id}:{self.bandit.env}:{key}".encode()).hexdigest()
        lineage = {"lineage_id": lineage_id, "replay_fingerprint": fingerprint,
                    "tenant_id": self.bandit.tenant_id, "env": self.bandit.env}
        if not self.learning_enabled:
            # The incumbent continues serving outside this offline artifact
            # path.  In particular, do not require a baseline or touch bandit
            # state while learning is disabled.
            report = PipelineReport(
                tenant_id=self.bandit.tenant_id, env=self.bandit.env,
                idempotency_key=key, candidate_id="", sample_count=len(rows),
                minimum_samples=self.minimum_samples, sufficient_data=False,
                gate_passed=False, shadow_passed=False,
                blocked_reason="policy_learning_disabled", metrics={}, candidate=None,
                gate_report=None, shadow_report=None, lineage=lineage,
                evidence={"replay_fingerprint": fingerprint,
                          "learning_enabled": False,
                          "incumbent_serving_unchanged": True})
            self._runs[cache_key] = (fingerprint, report)
            return report
        candidate_policy = candidate_policy or self._bandit_policy
        baseline_policy = baseline_policy or self.baseline_policy
        if baseline_policy is None:
            raise PipelineDataInsufficient("baseline epsilon-greedy policy is required")
        if len(rows) < self.minimum_samples:
            report = PipelineReport(
                tenant_id=self.bandit.tenant_id, env=self.bandit.env,
                idempotency_key=key, candidate_id="", sample_count=len(rows),
                minimum_samples=self.minimum_samples, sufficient_data=False,
                gate_passed=False, shadow_passed=False,
                blocked_reason="insufficient_data", metrics={}, candidate=None,
                gate_report=None, shadow_report=None, lineage=lineage,
                evidence={"replay_fingerprint": fingerprint})
            self._runs[cache_key] = (fingerprint, report)
            return report
        # Validate all required comparison dimensions before mutating the
        # contextual state.  Missing safety/cost/latency is not a partial
        # replay; it is an unsafe evidence window and must fail closed.
        for metric in _METRICS:
            self._metric_rows(rows, metric)
        snapshot = self.bandit.snapshot()
        try:
            self._update_bandit(rows)
            candidate = self.bandit.to_optimization_candidate(
                candidate_id=f"bandit:{self.bandit.tenant_id}:{self.bandit.policy_version}:{key}")
            comparisons, ope_reports = self._comparison(rows, candidate_policy, baseline_policy,
                                                        candidate.candidate_id)
        except FeatureAdapterError:
            self.bandit.rollback(snapshot)
            fallback = self._fallback(rows[0][1].context, "feature_adapter_unavailable",
                                      baseline_policy)
            report = self._fallback_report(
                key=key, fingerprint=fingerprint, lineage=lineage,
                sample_count=len(rows), fallback=fallback)
            self._runs[cache_key] = (fingerprint, report)
            return report
        except FeatureDataQualityError:
            self.bandit.rollback(snapshot)
            raise PolicyPipelineError("feature data quality error") from None
        payload = dict(candidate.payload)
        payload.update({"tenant_id": self.bandit.tenant_id, "env": self.bandit.env,
                        "serving_enabled": False, "idempotency_key": key,
                        "lineage": lineage,
                        "evidence": {"ope": {name: report.registry_payload
                                              for name, report in ope_reports.items()},
                                     "comparison": {name: item.as_dict()
                                                    for name, item in comparisons.items()}}})
        candidate = replace(candidate, payload=payload)
        provisional = PipelineReport(
            tenant_id=self.bandit.tenant_id, env=self.bandit.env,
            idempotency_key=key, candidate_id=candidate.candidate_id,
            sample_count=len(rows), minimum_samples=self.minimum_samples,
            sufficient_data=True, gate_passed=False, shadow_passed=False,
            blocked_reason=None, metrics=comparisons, candidate=candidate,
            gate_report=None, shadow_report=None, lineage=lineage,
            evidence=payload["evidence"])
        gate_report = await self._invoke(self.gate_adapter, candidate=candidate,
                                         events=tuple(raw for raw, _ in rows), report=provisional)
        gate_passed = self._gate_ok(gate_report)
        if not gate_passed:
            report = replace(provisional, gate_passed=False,
                             blocked_reason="change_gate_rejected", gate_report=gate_report,
                             evidence={**provisional.evidence,
                                       "gate": self._adapter_evidence(gate_report)})
            self._runs[cache_key] = (fingerprint, report)
            return report
        shadow_report = await self._invoke(self.shadow_adapter, candidate=candidate,
                                           events=tuple(raw for raw, _ in rows), report=provisional)
        shadow_passed = self._shadow_ok(shadow_report)
        report = replace(provisional, gate_passed=True, shadow_passed=shadow_passed,
                         blocked_reason=None if shadow_passed else "shadow_rejected",
                         gate_report=gate_report, shadow_report=shadow_report,
                         evidence={**provisional.evidence,
                                   "gate": self._adapter_evidence(gate_report),
                                   "shadow": self._adapter_evidence(shadow_report)})
        self._runs[cache_key] = (fingerprint, report)
        return report

    # ``evaluate`` is the descriptive name used by experiment adapters; keep
    # the orchestration entry point discoverable under both names.
    evaluate = run

    def run_sync(self, events: Iterable[Any], **kwargs: Any) -> PipelineReport:
        """Synchronous convenience for CLI/offline callers."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.run(events, **kwargs))
        raise PolicyPipelineError("run_sync cannot be called from a running event loop")


__all__ = [
    "FallbackReport", "GateAdapter", "MetricComparison", "PipelineConflict",
    "PipelineDataInsufficient", "PipelineReport", "PolicyPipeline",
    "PolicyPipelineError", "ShadowAdapter",
]
