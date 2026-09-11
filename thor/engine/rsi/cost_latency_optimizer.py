"""Cost/latency reward objective（3C4-3）。"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Iterable


@dataclass(frozen=True)
class CostLatencyObjective:
    reward_weight: float = 1.0
    cost_penalty: float = 1.0
    latency_penalty: float = 0.001

    def __post_init__(self):
        if any(not math.isfinite(v) or v < 0 for v in
               (self.reward_weight, self.cost_penalty, self.latency_penalty)):
            raise ValueError("objective weights must be finite and non-negative")

    def score(self, *, reward: float, cost_usd: float = 0.0,
              latency_ms: float = 0.0) -> float:
        if not all(math.isfinite(float(v)) for v in (reward, cost_usd, latency_ms)):
            raise ValueError("reward, cost and latency must be finite")
        if cost_usd < 0 or latency_ms < 0:
            raise ValueError("cost and latency must be non-negative")
        return (self.reward_weight * reward - self.cost_penalty * cost_usd -
                self.latency_penalty * latency_ms)


@dataclass(frozen=True)
class RewardSpecChange:
    objective: CostLatencyObjective
    reason: str
    confirmed_by: str = ""

    def require_human_confirmation(self) -> None:
        if not self.confirmed_by:
            raise PermissionError("RewardSpec changes require human confirmation")


class CostLatencyOptimizer:
    def __init__(self, objective: CostLatencyObjective | None = None):
        self.objective = objective or CostLatencyObjective()

    def evaluate(self, rows: Iterable[dict]) -> float:
        rows = tuple(rows)
        if not rows:
            raise ValueError("at least one observation is required")
        return sum(self.objective.score(
            reward=float(r.get("reward", 0)), cost_usd=float(r.get("cost_usd", 0)),
            latency_ms=float(r.get("latency_ms", 0))) for r in rows) / len(rows)
