"""Multi-Armed Bandit traffic mode (batch 3D2-3).

This is the experiment-level equivalent of the 3C4-1 epsilon-greedy/EWMA
threshold bandit.  It chooses among candidate arms, keeps a unit on the same
arm for the life of an assignment, and emits auditable decision/observation
facts.  The router does not write an Experiment table itself.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import math
import random
from typing import Any, Callable, Iterable


class MABContractError(ValueError):
    pass


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class MABAssignment:
    experiment_id: str
    tenant_id: str
    env: str
    unit_id: str
    arm: str
    sequence: int
    explored: bool
    assigned_at: str

    def as_fact(self) -> dict[str, Any]:
        return {**asdict(self), "kind": "experiment.mab.assignment"}


@dataclass(frozen=True)
class MABObservation:
    assignment: MABAssignment
    reward: float
    success: bool = True
    observed_at: str = ""

    def as_fact(self) -> dict[str, Any]:
        return {**self.assignment.as_fact(), "kind": "experiment.mab.observation",
                "reward": self.reward, "success": self.success,
                "observed_at": self.observed_at or _timestamp()}


@dataclass
class _Arm:
    name: str
    count: int = 0
    ewma: float = 0.0


class MABRouter:
    """Epsilon-greedy + EWMA allocator with per-unit assignment stickiness."""

    def __init__(self, *, experiment_id: str, arms: Iterable[str],
                 tenant_id: str, env: str = "prod", epsilon: float = 0.05,
                 ewma_alpha: float = 0.25, seed: int | None = None,
                 sink: Callable[[dict[str, Any]], None] | None = None):
        values = tuple(str(a).strip() for a in arms)
        if not experiment_id or not tenant_id:
            raise MABContractError("experiment_id and tenant_id are required")
        if env not in {"sim", "prod"}:
            raise MABContractError("env must be sim or prod")
        if not values or any(not a for a in values) or len(set(values)) != len(values):
            raise MABContractError("arms must be non-empty and unique")
        if not 0 <= epsilon <= 1 or not 0 < ewma_alpha <= 1:
            raise MABContractError("epsilon must be [0,1], ewma_alpha must be (0,1]")
        self.experiment_id, self.tenant_id, self.env = experiment_id, tenant_id, env
        self.epsilon, self.ewma_alpha = epsilon, ewma_alpha
        self._arms = {name: _Arm(name) for name in values}
        self._assignments: dict[str, MABAssignment] = {}
        self._observations: list[MABObservation] = []
        self._facts: list[dict[str, Any]] = []
        self._rng = random.Random(seed)
        self._sequence = 0
        self._sink = sink

    @property
    def arms(self) -> tuple[str, ...]:
        return tuple(self._arms)

    @property
    def observations(self) -> tuple[MABObservation, ...]:
        return tuple(self._observations)

    def assign(self, unit_id: str) -> MABAssignment:
        if not str(unit_id).strip():
            raise MABContractError("unit_id is required")
        previous = self._assignments.get(unit_id)
        if previous is not None:
            return previous
        self._sequence += 1
        untried = [arm for arm in self._arms.values() if arm.count == 0]
        explored = bool(untried) or self._rng.random() < self.epsilon
        arm = untried[0] if untried else (
            self._rng.choice(tuple(self._arms.values())) if explored
            else max(self._arms.values(), key=lambda item: (item.ewma, -item.count)))
        assignment = MABAssignment(self.experiment_id, self.tenant_id, self.env,
                                   unit_id, arm.name, self._sequence, explored,
                                   _timestamp())
        self._assignments[unit_id] = assignment
        self._facts.append(assignment.as_fact())
        if self._sink:
            self._sink(assignment.as_fact())
        return assignment

    # Mirror the 3C4-1 ThresholdBandit API while retaining per-unit stickiness.
    choose = assign

    def observe(self, assignment: MABAssignment, reward: float,
                *, success: bool = True) -> MABObservation:
        if (assignment.experiment_id != self.experiment_id or
                assignment.tenant_id != self.tenant_id or
                assignment.env != self.env):
            raise MABContractError("assignment belongs to another experiment scope")
        if self._assignments.get(assignment.unit_id) != assignment:
            raise MABContractError("assignment is unknown or was not issued by this router")
        if not math.isfinite(float(reward)):
            raise MABContractError("reward must be finite")
        arm = self._arms.get(assignment.arm)
        if arm is None:
            raise MABContractError(f"unknown arm {assignment.arm!r}")
        arm.count += 1
        value = float(reward)
        arm.ewma = value if arm.count == 1 else self.ewma_alpha * value + (1 - self.ewma_alpha) * arm.ewma
        result = MABObservation(assignment, value, bool(success), _timestamp())
        self._observations.append(result)
        self._facts.append(result.as_fact())
        if self._sink:
            self._sink(result.as_fact())
        return result

    def state(self) -> dict[str, dict[str, float | int]]:
        return {name: {"count": arm.count, "ewma": arm.ewma}
                for name, arm in self._arms.items()}

    def assignment_for(self, unit_id: str) -> MABAssignment | None:
        return self._assignments.get(unit_id)

    def facts(self) -> tuple[dict[str, Any], ...]:
        """Return an audit snapshot suitable for fact_experiments ingestion."""
        return tuple(self._facts)


MultiArmedBandit = MABRouter
