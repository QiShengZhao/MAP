"""Offline policy evaluation baselines (3F0-1).

IPS and SNIPS consume logged behavior-policy propensities only.  They are
deliberately pure replay computations: no router, network client, database
write, or online policy mutation is involved.  ``OPEReport.registry_payload``
matches the scalar/metadata shape accepted by the existing EvalRegistry run
repository, while leaving gate decisions to EvalRegistry's normal path.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from numbers import Real
from typing import Any, Callable, Iterable, Mapping, Protocol


class OPEError(ValueError):
    """Malformed log, unsupported scope or invalid estimator input."""


def _scope(tenant_id: Any, env: Any) -> tuple[str, str]:
    if not isinstance(tenant_id, str) or not tenant_id.strip():
        raise OPEError("tenant_id is required")
    if env not in {"sim", "prod"}:
        raise OPEError(f"unsupported env: {env!r}")
    return tenant_id.strip(), env


def _finite(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise OPEError(f"{name} must be a finite number")
    result = float(value)
    if not math.isfinite(result):
        raise OPEError(f"{name} must be a finite number")
    return result


@dataclass(frozen=True)
class LoggedBanditEvent:
    """One offline row; missing behavior propensity is a hard error."""

    tenant_id: str
    env: str
    context: Mapping[str, Any]
    action: str
    reward: float
    propensity: float | None = None
    run_id: str = ""

    def __post_init__(self) -> None:
        tenant, env = _scope(self.tenant_id, self.env)
        object.__setattr__(self, "tenant_id", tenant)
        object.__setattr__(self, "env", env)
        if not isinstance(self.context, Mapping):
            raise OPEError("context must be a mapping")
        if not isinstance(self.action, str) or not self.action.strip():
            raise OPEError("action is required")
        object.__setattr__(self, "action", self.action.strip())
        object.__setattr__(self, "reward", _finite(self.reward, "reward"))
        propensity = _finite(self.propensity, "behavior propensity")
        if not 0 < propensity <= 1:
            raise OPEError("behavior propensity must be in (0, 1]")
        object.__setattr__(self, "propensity", propensity)


class TargetPolicy(Protocol):
    def __call__(self, context: Mapping[str, Any]) -> Any: ...


def _coerce_event(row: LoggedBanditEvent | Mapping[str, Any] | Any) -> LoggedBanditEvent:
    if isinstance(row, LoggedBanditEvent):
        return row
    if isinstance(row, Mapping):
        get = row.get
    else:
        get = lambda key, default=None: getattr(row, key, default)
    propensity = get("propensity")
    if propensity is None:
        propensity = get("behavior_propensity")
    return LoggedBanditEvent(
        tenant_id=str(get("tenant_id", "")), env=str(get("env", "")),
        context=get("context", {}), action=str(get("action", "")),
        reward=get("reward"), propensity=propensity,
        run_id=str(get("run_id", "") or ""))


def _target_probability(policy: Any, event: LoggedBanditEvent) -> float:
    if isinstance(policy, Mapping):
        result = policy.get(event.action, 0.0)
    elif hasattr(policy, "probability"):
        result = policy.probability(event.context, event.action)
    elif callable(policy):
        result = policy(event.context)
    else:
        raise OPEError("target policy must be callable, mapping or probability provider")
    if isinstance(result, Mapping):
        result = result.get(event.action, 0.0)
    elif isinstance(result, str):
        result = 1.0 if result == event.action else 0.0
    value = _finite(result, "target action probability")
    if not 0 <= value <= 1:
        raise OPEError("target action probability must be in [0, 1]")
    return value


@dataclass(frozen=True)
class OPEReport:
    """IPS/SNIPS result with an EvalRegistry-compatible public payload."""

    estimator: str
    tenant_id: str
    env: str
    policy_version: str
    estimate: float
    sample_count: int
    support_count: int
    effective_sample_size: float
    weight_sum: float
    candidate_id: str = ""
    suite_key: str = "ope"
    suite_id: str = ""
    diagnostics: Mapping[str, Any] = field(default_factory=dict)

    @property
    def pass_rate(self) -> float:
        return self.estimate

    def as_dict(self) -> dict[str, Any]:
        return {
            "estimator": self.estimator, "tenant_id": self.tenant_id,
            "env": self.env, "policy_version": self.policy_version,
            "estimate": self.estimate, "sample_count": self.sample_count,
            "support_count": self.support_count,
            "effective_sample_size": self.effective_sample_size,
            "weight_sum": self.weight_sum, "candidate_id": self.candidate_id,
            "suite_key": self.suite_key, "diagnostics": dict(self.diagnostics),
            "suite_id": self.suite_id,
        }

    @property
    def registry_payload(self) -> dict[str, Any]:
        """Fields accepted by EvalRegistry run/result adapters."""
        return {
            "tenant_id": self.tenant_id,
            "suite_id": self.suite_id or None,
            "run_key": f"{self.suite_key}:{self.policy_version}:{self.estimator}",
            "trigger": "ope",
            "candidate_id": self.candidate_id or None,
            "gate_passed": None,
            "pass_rate": self.estimate,
            "visible_pass_rate": self.estimate,
            "held_out_pass_rate": None,
            "metadata": self.as_dict(),
            "metrics": {"ope_estimate": self.estimate,
                        "effective_sample_size": self.effective_sample_size},
        }

    to_eval_registry_payload = registry_payload.fget
    eval_registry_payload = registry_payload


class OffPolicyEvaluator:
    """Compute IPS/SNIPS for one tenant/environment replay window."""

    def __init__(self, *, tenant_id: str, env: str,
                 policy_version: str = "v1", suite_key: str = "ope",
                 candidate_id: str = "", suite_id: str = "") -> None:
        tenant, env = _scope(tenant_id, env)
        if not isinstance(policy_version, str) or not policy_version.strip():
            raise OPEError("policy_version is required")
        if not isinstance(suite_key, str) or not suite_key.strip():
            raise OPEError("suite_key is required")
        self.tenant_id, self.env = tenant, env
        self.policy_version, self.suite_key = policy_version.strip(), suite_key.strip()
        self.candidate_id = candidate_id.strip() if isinstance(candidate_id, str) else ""
        self.suite_id = suite_id.strip() if isinstance(suite_id, str) else ""

    def _rows(self, events: Iterable[LoggedBanditEvent | Mapping[str, Any] | Any]
              ) -> tuple[LoggedBanditEvent, ...]:
        rows = tuple(_coerce_event(event) for event in events)
        if not rows:
            raise OPEError("offline replay requires at least one event")
        if any(row.tenant_id != self.tenant_id or row.env != self.env for row in rows):
            raise OPEError("offline replay rows must share tenant_id and env")
        return rows

    def evaluate(self, events: Iterable[LoggedBanditEvent | Mapping[str, Any] | Any],
                 target_policy: Any, *, estimator: str = "snips") -> OPEReport:
        rows = self._rows(events)
        if estimator not in {"ips", "snips"}:
            raise OPEError("estimator must be 'ips' or 'snips'")
        weights = tuple(_target_probability(target_policy, row) / row.propensity
                        for row in rows)
        weighted_rewards = tuple(weight * row.reward
                                 for weight, row in zip(weights, rows))
        total_weight = sum(weights)
        if estimator == "snips":
            if total_weight <= 0:
                raise OPEError("SNIPS has no target-policy support in replay")
            estimate = sum(weighted_rewards) / total_weight
        else:
            estimate = sum(weighted_rewards) / len(rows)
        squared = sum(weight * weight for weight in weights)
        effective = (total_weight * total_weight / squared) if squared else 0.0
        return OPEReport(
            estimator=estimator, tenant_id=self.tenant_id, env=self.env,
            policy_version=self.policy_version, estimate=float(estimate),
            sample_count=len(rows), support_count=sum(weight > 0 for weight in weights),
            effective_sample_size=float(effective), weight_sum=float(total_weight),
            candidate_id=self.candidate_id, suite_key=self.suite_key,
            suite_id=self.suite_id,
            diagnostics={"max_weight": max(weights), "min_propensity": min(
                row.propensity for row in rows)},
        )

    def ips(self, events: Iterable[Any], target_policy: Any) -> OPEReport:
        return self.evaluate(events, target_policy, estimator="ips")

    def snips(self, events: Iterable[Any], target_policy: Any) -> OPEReport:
        return self.evaluate(events, target_policy, estimator="snips")


def ips(events: Iterable[Any], target_policy: Any, *, tenant_id: str, env: str,
        policy_version: str = "v1", suite_key: str = "ope",
        candidate_id: str = "", suite_id: str = "") -> OPEReport:
    return OffPolicyEvaluator(
        tenant_id=tenant_id, env=env, policy_version=policy_version,
        suite_key=suite_key, candidate_id=candidate_id, suite_id=suite_id).ips(
            events, target_policy)


def snips(events: Iterable[Any], target_policy: Any, *, tenant_id: str, env: str,
          policy_version: str = "v1", suite_key: str = "ope",
          candidate_id: str = "", suite_id: str = "") -> OPEReport:
    return OffPolicyEvaluator(
        tenant_id=tenant_id, env=env, policy_version=policy_version,
        suite_key=suite_key, candidate_id=candidate_id, suite_id=suite_id).snips(
            events, target_policy)


IPS = ips
SNIPS = snips

__all__ = [
    "OPEError", "LoggedBanditEvent", "OPEReport", "OffPolicyEvaluator",
    "ips", "snips", "IPS", "SNIPS",
]
