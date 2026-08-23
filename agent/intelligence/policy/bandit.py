"""Versioned contextual bandit state for offline policy search (3F0-2).

The bandit is an artifact generator, not a serving switch.  Decisions and
updates are deterministic for a seed, snapshots contain the complete mutable
state (including RNG state), and rollback is scope/policy checked.  Signal
features arrive through a small adapter protocol so domain-specific signal
registries stay outside this module.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import random
import re
from dataclasses import dataclass, field
from numbers import Real
from typing import Any, Mapping, Protocol


class BanditError(ValueError):
    """Invalid bandit scope, feature, state or policy artifact."""


class FeatureAdapterError(BanditError):
    """The signal adapter is unavailable or cannot produce features."""


class FeatureDataQualityError(BanditError):
    """A feature value/name is malformed or unsafe; never fallback silently."""


class SignalFeatureAdapter(Protocol):
    """Adapter from registered Signal context to numeric policy features."""

    version: str

    def features(self, context: Mapping[str, Any]) -> Mapping[str, float]: ...


_SENSITIVE_FEATURE_PARTS = frozenset({
    "token", "password", "secret", "credential", "authorization", "cookie",
    "apikey", "privatekey", "accesstoken", "accesskey", "sessiontoken",
})
_SENSITIVE_FEATURE_PAIRS = frozenset({
    ("api", "key"), ("private", "key"), ("access", "token"),
    ("access", "key"), ("session", "token"),
})


def _is_sensitive_feature_name(name: str) -> bool:
    """Reject credential-like feature names, including common separators/case."""
    normalized = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    parts = tuple(part for part in normalized.split("_") if part)
    compact = "".join(parts)
    return (compact in _SENSITIVE_FEATURE_PARTS or
            any(part in _SENSITIVE_FEATURE_PARTS for part in parts) or
            any(tuple(parts[index:index + 2]) in _SENSITIVE_FEATURE_PAIRS
                for index in range(max(0, len(parts) - 1))))


def _finite(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise BanditError(f"{name} must be a finite number")
    result = float(value)
    if not math.isfinite(result):
        raise BanditError(f"{name} must be a finite number")
    return result


def _features(adapter: Any, context: Mapping[str, Any]) -> dict[str, float]:
    if not isinstance(context, Mapping):
        raise FeatureAdapterError("bandit context must be a mapping")
    fn = adapter.features if hasattr(adapter, "features") else adapter
    if not callable(fn):
        raise FeatureAdapterError("feature adapter must provide features(context)")
    try:
        raw = fn(context)
    except FeatureDataQualityError:
        raise
    except Exception as exc:
        raise FeatureAdapterError("feature adapter failed") from exc
    if not isinstance(raw, Mapping) or not raw:
        raise FeatureAdapterError("feature adapter returned no features")
    out = {}
    for name, value in raw.items():
        if not isinstance(name, str) or not name.strip():
            raise FeatureDataQualityError("feature names must be non-empty strings")
        if _is_sensitive_feature_name(name):
            # Do not echo the rejected key; feature names can themselves carry
            # credential material and must never reach state or diagnostics.
            raise FeatureDataQualityError("sensitive feature name is not allowed")
        try:
            out[name] = _finite(value, f"feature {name!r}")
        except BanditError as exc:
            # Feature names/values can be user-controlled.  Do not echo them
            # into an exception which may be persisted in an audit report.
            raise FeatureDataQualityError("feature data quality error") from exc
    if any(not name.strip() for name in out):
        raise FeatureDataQualityError("feature names must be non-empty")
    return dict(sorted(out.items()))


def _scope(tenant_id: Any, env: Any) -> tuple[str, str]:
    if not isinstance(tenant_id, str) or not tenant_id.strip():
        raise BanditError("tenant_id is required")
    if env not in {"sim", "prod"}:
        raise BanditError(f"unsupported env: {env!r}")
    return tenant_id.strip(), env


@dataclass(frozen=True)
class BanditDecision:
    tenant_id: str
    env: str
    policy_version: int
    action: str
    propensity: float
    scores: Mapping[str, float]
    features: Mapping[str, float]
    explored: bool
    sequence: int

    def __post_init__(self) -> None:
        _scope(self.tenant_id, self.env)
        if not isinstance(self.policy_version, int) or self.policy_version < 1:
            raise BanditError("decision policy_version must be positive")
        if not isinstance(self.action, str) or not self.action.strip():
            raise BanditError("decision action is required")
        propensity = _finite(self.propensity, "decision propensity")
        if not 0 < propensity <= 1:
            raise BanditError("decision propensity must be in (0, 1]")
        if not isinstance(self.sequence, int) or self.sequence < 1:
            raise BanditError("decision sequence must be positive")


@dataclass(frozen=True)
class BanditSnapshot:
    tenant_id: str
    env: str
    policy_version: int
    seed: int
    feature_schema_version: str
    state_version: int
    counts: Mapping[str, int]
    weights: Mapping[str, Mapping[str, float]]
    rng_state: object
    sequence: int
    snapshot_id: str


class ContextualBandit:
    """A deterministic epsilon-greedy contextual policy for offline replay."""

    def __init__(self, *, tenant_id: str, env: str,
                 actions: tuple[str, ...] | list[str], feature_adapter: Any,
                 seed: int, policy_version: int = 1, epsilon: float = 0.1,
                 learning_rate: float = 0.05) -> None:
        tenant, env = _scope(tenant_id, env)
        actions = tuple(str(action).strip() for action in actions)
        if not actions or any(not action for action in actions):
            raise BanditError("actions must be non-empty")
        if len(set(actions)) != len(actions):
            raise BanditError("actions must be unique")
        if not isinstance(seed, int) or isinstance(seed, bool):
            raise BanditError("seed must be an integer")
        if not isinstance(policy_version, int) or policy_version < 1:
            raise BanditError("policy_version must be positive")
        epsilon = _finite(epsilon, "epsilon")
        if not 0 <= epsilon <= 1:
            raise BanditError("epsilon must be in [0, 1]")
        learning_rate = _finite(learning_rate, "learning_rate")
        if learning_rate <= 0:
            raise BanditError("learning_rate must be > 0")
        if feature_adapter is None:
            raise BanditError("feature_adapter is required")
        schema = str(getattr(feature_adapter, "version", "v1")).strip()
        if not schema:
            raise BanditError("feature adapter version is required")
        self.tenant_id, self.env = tenant, env
        self.actions = tuple(sorted(actions))
        self.feature_adapter = feature_adapter
        self.seed, self.policy_version = seed, policy_version
        self.epsilon, self.learning_rate = epsilon, learning_rate
        self.feature_schema_version = schema
        self._rng = random.Random(seed)
        self._weights: dict[str, dict[str, float]] = {action: {} for action in self.actions}
        self._counts: dict[str, int] = {action: 0 for action in self.actions}
        self._sequence = 0
        self._state_version = 1

    @property
    def serving_enabled(self) -> bool:
        """Always false: this artifact never mutates a live route."""
        return False

    def _scores(self, features: Mapping[str, float]) -> dict[str, float]:
        return {
            action: sum(self._weights[action].get(name, 0.0) * value
                        for name, value in features.items())
            for action in self.actions
        }

    def select(self, context: Mapping[str, Any]) -> BanditDecision:
        features = self.extract_features(context)
        scores = self._scores(features)
        best_score = max(scores.values())
        greedy = min(action for action in self.actions
                      if scores[action] == best_score)
        explored = self._rng.random() < self.epsilon
        action = (self._rng.choice(self.actions) if explored else greedy)
        n_actions = len(self.actions)
        propensity = self.epsilon / n_actions + (
            (1 - self.epsilon) if action == greedy else 0.0)
        self._sequence += 1
        return BanditDecision(
            tenant_id=self.tenant_id, env=self.env,
            policy_version=self.policy_version, action=action,
            propensity=float(propensity), scores=dict(scores),
            features=features, explored=explored, sequence=self._sequence)

    choose = select

    def extract_features(self, context: Mapping[str, Any]) -> dict[str, float]:
        """Extract validated features without advancing bandit state.

        Pipeline replay uses this boundary so signal-adapter failures have a
        distinct, non-sensitive error class and can safely trigger the
        injected incumbent fallback.
        """
        return _features(self.feature_adapter, context)

    def observe(self, decision: BanditDecision, reward: float,
                context: Mapping[str, Any] | None = None) -> None:
        if not isinstance(decision, BanditDecision):
            raise BanditError("observe requires BanditDecision")
        if (decision.tenant_id != self.tenant_id or decision.env != self.env or
                decision.policy_version != self.policy_version):
            raise BanditError("decision scope/version does not match bandit")
        if decision.action not in self._weights:
            raise BanditError(f"unknown action {decision.action!r}")
        features = self.extract_features(context) if context is not None \
            else dict(decision.features)
        reward = _finite(reward, "reward")
        weights = self._weights[decision.action]
        for name, value in features.items():
            weights[name] = weights.get(name, 0.0) + self.learning_rate * reward * value
        self._counts[decision.action] += 1
        self._state_version += 1

    update = observe

    def state(self) -> dict[str, Any]:
        return {
            "tenant_id": self.tenant_id, "env": self.env,
            "policy_version": self.policy_version, "seed": self.seed,
            "feature_schema_version": self.feature_schema_version,
            "state_version": self._state_version,
            "counts": dict(self._counts),
            "weights": copy.deepcopy(self._weights),
            "sequence": self._sequence,
            "serving_enabled": False,
        }

    def snapshot(self) -> BanditSnapshot:
        payload = {
            "tenant_id": self.tenant_id, "env": self.env,
            "policy_version": self.policy_version, "seed": self.seed,
            "feature_schema_version": self.feature_schema_version,
            "state_version": self._state_version,
            "counts": self._counts, "weights": self._weights,
            "sequence": self._sequence,
        }
        snapshot_id = hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        return BanditSnapshot(
            tenant_id=self.tenant_id, env=self.env,
            policy_version=self.policy_version, seed=self.seed,
            feature_schema_version=self.feature_schema_version,
            state_version=self._state_version, counts=copy.deepcopy(self._counts),
            weights=copy.deepcopy(self._weights), rng_state=self._rng.getstate(),
            sequence=self._sequence, snapshot_id=snapshot_id)

    def rollback(self, snapshot: BanditSnapshot) -> None:
        if not isinstance(snapshot, BanditSnapshot):
            raise BanditError("rollback requires BanditSnapshot")
        if (snapshot.tenant_id != self.tenant_id or snapshot.env != self.env or
                snapshot.policy_version != self.policy_version or
                snapshot.seed != self.seed or
                snapshot.feature_schema_version != self.feature_schema_version):
            raise BanditError("snapshot scope/version does not match bandit")
        self._counts = dict(snapshot.counts)
        self._weights = {action: dict(values)
                         for action, values in snapshot.weights.items()}
        self._state_version = snapshot.state_version
        self._sequence = snapshot.sequence
        self._rng.setstate(snapshot.rng_state)

    def to_optimization_candidate(self, *, candidate_id: str | None = None):
        """Map this offline artifact to the existing OptimizationCandidate contract."""
        from agent.engine.eval.change_gate import ChangeDescriptor, ChangeType
        from agent.engine.rsi.levels import SelfImproveLevel
        from agent.engine.rsi.optimization_job import OptimizationCandidate, SearchSpace

        target = f"contextual-policy:{self.tenant_id}:{self.policy_version}"
        candidate_id = candidate_id or f"bandit:{self.tenant_id}:{self.policy_version}"
        search_space = SearchSpace(choices={"policy_version": (str(self.policy_version),)})
        return OptimizationCandidate(
            candidate_id=candidate_id,
            descriptor=ChangeDescriptor(
                change_type=ChangeType.MODEL, rsi_level=SelfImproveLevel.L_A,
                target=target, description="offline contextual bandit policy"),
            search_space=search_space,
            params={"policy_version": str(self.policy_version)},
            payload={"tenant_id": self.tenant_id, "env": self.env,
                     "policy_version": self.policy_version,
                     "feature_schema_version": self.feature_schema_version,
                     "state": self.state(), "serving_enabled": False})


__all__ = [
    "BanditError", "FeatureAdapterError", "FeatureDataQualityError",
    "SignalFeatureAdapter", "BanditDecision", "BanditSnapshot",
    "ContextualBandit",
]
