"""A/B significance analysis, guardrail linkage and Registry reports (3D2-3).

The implementation intentionally has no scipy dependency.  Binary metrics use
a two-proportion z-test; continuous metrics use a Welch z approximation.  The
normal approximation is appropriate for the experiment gate's first-pass
decision and, importantly, returns ``None``/not-ready for undersized samples
instead of pretending that missing data means zero performance.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from math import erf, isfinite, sqrt
from statistics import mean, variance
from typing import Any, Callable, Iterable, Mapping
from uuid import uuid4


class AnalysisError(ValueError):
    pass


class MetricNotRegisteredError(AnalysisError):
    pass


def _normal_cdf(value: float) -> float:
    return 0.5 * (1.0 + erf(value / sqrt(2.0)))


def _p_from_z(z: float) -> float:
    return max(0.0, min(1.0, 2.0 * (1.0 - _normal_cdf(abs(z)))))


def _numbers(values: Iterable[float], name: str) -> tuple[float, ...]:
    result = tuple(float(v) for v in values)
    if any(not isfinite(v) for v in result):
        raise AnalysisError(f"{name} contains a non-finite value")
    return result


@dataclass(frozen=True)
class GuardrailRule:
    metric_name: str
    # Maximum tolerated relative regression.  0.05 means at most 5% worse.
    max_regression: float = 0.0
    higher_is_better: bool = True
    min_sample_size: int = 2

    def __post_init__(self) -> None:
        if not self.metric_name.strip():
            raise AnalysisError("guardrail metric_name is required")
        if self.max_regression < 0:
            raise AnalysisError("max_regression cannot be negative")
        if self.min_sample_size < 1:
            raise AnalysisError("min_sample_size must be positive")


@dataclass(frozen=True)
class GuardrailEvaluation:
    metric_name: str
    control_mean: float | None
    variant_mean: float | None
    relative_change: float | None
    passed: bool
    ready: bool
    reason: str


@dataclass(frozen=True)
class MetricRegistryReport:
    """Registry-shaped result; it references a metric name, never caller SQL."""

    report_id: str
    experiment_id: str
    metric_name: str
    metric_source: str
    metric_version: int | None
    env: str
    status: str
    control_n: int
    variant_n: int
    control_mean: float | None
    variant_mean: float | None
    uplift: float | None
    p_value: float | None
    significant: bool
    guardrails_passed: bool
    eligible_for_promotion: bool
    guardrails: tuple[dict[str, Any], ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ABAnalysisReport:
    experiment_id: str
    metric_name: str
    env: str
    method: str
    alpha: float
    min_sample_size: int
    control_n: int
    variant_n: int
    control_mean: float | None
    variant_mean: float | None
    absolute_uplift: float | None
    relative_uplift: float | None
    p_value: float | None
    confidence_interval: tuple[float, float] | None
    significant: bool
    ready: bool
    guardrails_passed: bool
    stop_recommended: bool
    guardrails: tuple[GuardrailEvaluation, ...] = ()
    registry_report: MetricRegistryReport | None = None

    @property
    def uplift(self) -> float | None:
        """Relative uplift, retained as the short API name used by reports."""
        return self.relative_uplift

    @property
    def status(self) -> str:
        if self.registry_report is not None:
            return self.registry_report.status
        return "promote" if self.significant and self.guardrails_passed else "observe"

    @property
    def eligible_for_promotion(self) -> bool:
        return bool(self.registry_report and self.registry_report.eligible_for_promotion)

    def as_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["guardrails"] = [asdict(g) for g in self.guardrails]
        if self.registry_report:
            value["registry_report"] = self.registry_report.as_dict()
        return value


class InMemoryReportRegistry:
    """Small Registry sink useful in sim and as a test double for 3I."""

    def __init__(self, metric_names: Iterable[str] | None = None):
        self.metric_names = set(metric_names or ())
        self.reports: list[MetricRegistryReport] = []

    def register_metric(self, name: str) -> None:
        self.metric_names.add(name)

    def accepts(self, name: str) -> bool:
        return not self.metric_names or name in self.metric_names

    def publish(self, report: MetricRegistryReport) -> MetricRegistryReport:
        self.reports.append(report)
        return report


def _relative_change(control: float, variant: float) -> float | None:
    if control == 0:
        return None if variant == 0 else (float("inf") if variant > 0 else float("-inf"))
    return (variant - control) / abs(control)


def _guardrail_eval(rule: GuardrailRule, control: tuple[float, ...],
                    variant: tuple[float, ...]) -> GuardrailEvaluation:
    if len(control) < rule.min_sample_size or len(variant) < rule.min_sample_size:
        return GuardrailEvaluation(rule.metric_name, None, None, None, False,
                                   False, "insufficient samples")
    c, v = mean(control), mean(variant)
    change = _relative_change(c, v)
    if change is None:
        passed = v == c
    elif rule.higher_is_better:
        passed = change >= -rule.max_regression
    else:
        # Lower is better: a positive change is a regression.
        passed = change <= rule.max_regression
    return GuardrailEvaluation(rule.metric_name, c, v, change, passed, True,
                               "ok" if passed else "guardrail regression")


class ABAnalyzer:
    """Analyze one primary metric and optionally stop on guardrail failure."""

    def __init__(self, *, alpha: float = 0.05, min_sample_size: int = 2,
                 metric_registry: Any = None,
                 report_sink: Callable[[MetricRegistryReport], Any] | None = None,
                 on_guardrail_failure: Callable[[ABAnalysisReport], Any] | None = None):
        if not 0 < alpha < 1:
            raise AnalysisError("alpha must be between 0 and 1")
        if min_sample_size < 2:
            raise AnalysisError("min_sample_size must be at least 2")
        self.alpha = alpha
        self.min_sample_size = min_sample_size
        self.metric_registry = metric_registry
        if report_sink is None and metric_registry is not None and hasattr(metric_registry, "publish"):
            report_sink = metric_registry.publish
        self.report_sink = report_sink
        self.on_guardrail_failure = on_guardrail_failure

    def _check_metric(self, name: str) -> None:
        registry = self.metric_registry
        if registry is None:
            return
        accepted = registry.accepts(name) if hasattr(registry, "accepts") else (
            name in registry if isinstance(registry, (set, frozenset, Mapping, tuple, list))
            else True)
        if not accepted:
            raise MetricNotRegisteredError(f"metric not registered: {name!r}")

    def analyze(self, *, experiment_id: str, metric_name: str,
                control: Iterable[float], variant: Iterable[float],
                env: str, guardrails: Mapping[GuardrailRule | str,
                                               tuple[Iterable[float], Iterable[float]]] | None = None,
                metric_version: int | None = None,
                binary: bool | None = None) -> ABAnalysisReport:
        if not experiment_id or not metric_name:
            raise AnalysisError("experiment_id and metric_name are required")
        if env not in {"sim", "prod"}:
            raise AnalysisError("env must be sim or prod")
        self._check_metric(metric_name)
        c, v = _numbers(control, "control"), _numbers(variant, "variant")
        ready = len(c) >= self.min_sample_size and len(v) >= self.min_sample_size
        inferred_binary = bool(c or v) and all(x in {0.0, 1.0} for x in c + v)
        use_binary = inferred_binary if binary is None else binary
        method = "two_proportion_z" if use_binary else "welch_z"
        cmean = mean(c) if c else None
        vmean = mean(v) if v else None
        absolute = (vmean - cmean) if cmean is not None and vmean is not None else None
        relative = _relative_change(cmean, vmean) if cmean is not None and vmean is not None else None
        p_value: float | None = None
        ci: tuple[float, float] | None = None
        if ready:
            if use_binary:
                p_pool = (sum(c) + sum(v)) / (len(c) + len(v))
                se = sqrt(p_pool * (1 - p_pool) * (1 / len(c) + 1 / len(v)))
                if se == 0:
                    p_value = 0.0 if absolute else 1.0
                    ci = (absolute or 0.0, absolute or 0.0)
                else:
                    z = absolute / se
                    p_value = _p_from_z(z)
                    margin = 1.96 * se
                    ci = (absolute - margin, absolute + margin)
            else:
                vc = variance(c) if len(c) > 1 else 0.0
                vv = variance(v) if len(v) > 1 else 0.0
                se = sqrt(vc / len(c) + vv / len(v))
                if se == 0:
                    p_value = 0.0 if absolute else 1.0
                    ci = (absolute or 0.0, absolute or 0.0)
                else:
                    z = absolute / se
                    p_value = _p_from_z(z)
                    margin = 1.96 * se
                    ci = (absolute - margin, absolute + margin)
        significant = bool(ready and p_value is not None and p_value < self.alpha)
        guard_results: list[GuardrailEvaluation] = []
        for raw_rule, values in (guardrails or {}).items():
            rule = raw_rule if isinstance(raw_rule, GuardrailRule) else GuardrailRule(str(raw_rule))
            self._check_metric(rule.metric_name)
            gc, gv = _numbers(values[0], f"guardrail {rule.metric_name} control"), _numbers(values[1], f"guardrail {rule.metric_name} variant")
            guard_results.append(_guardrail_eval(rule, gc, gv))
        guardrails_ready = all(g.ready for g in guard_results)
        guardrails_passed = all(g.passed for g in guard_results) if guard_results else True
        stop = any(g.ready and not g.passed for g in guard_results)
        # Only production evidence can authorize a promotion.  A sim result is
        # still useful, but cannot be mislabeled as a production conclusion.
        eligible = env == "prod" and ready and significant and guardrails_ready and guardrails_passed
        status = "promote" if eligible else ("stop" if stop else ("insufficient_data" if not ready else "observe"))
        registry_report = MetricRegistryReport(
            report_id=str(uuid4()), experiment_id=experiment_id,
            metric_name=metric_name, metric_source=f"metric_registry:{metric_name}",
            metric_version=metric_version, env=env, status=status,
            control_n=len(c), variant_n=len(v), control_mean=cmean,
            variant_mean=vmean, uplift=relative, p_value=p_value,
            significant=significant, guardrails_passed=guardrails_passed,
            eligible_for_promotion=eligible,
            guardrails=tuple(asdict(item) for item in guard_results))
        if self.report_sink:
            self.report_sink(registry_report)
        report = ABAnalysisReport(
            experiment_id, metric_name, env, method, self.alpha,
            self.min_sample_size, len(c), len(v), cmean, vmean, absolute,
            relative, p_value, ci, significant, ready, guardrails_passed, stop,
            tuple(guard_results), registry_report)
        if stop and self.on_guardrail_failure:
            self.on_guardrail_failure(report)
        return report


def analyze_ab(**kwargs: Any) -> ABAnalysisReport:
    """Functional convenience wrapper for jobs that do not retain an analyzer."""
    options = {key: kwargs.pop(key) for key in ("alpha", "min_sample_size",
                                                 "metric_registry", "report_sink",
                                                 "on_guardrail_failure") if key in kwargs}
    return ABAnalyzer(**options).analyze(**kwargs)
