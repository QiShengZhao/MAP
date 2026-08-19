"""窄通路剧本阈值 bandit（3C4-1）。

这是一个可审计、单参数的在线态，而不是把 bandit 决策藏在调用方的
``random`` 分支里。每次选择和更新都会产生 fact 形状的记录，调用方可以把
记录送入事实总线；引擎层不负责写库。
"""
from __future__ import annotations

import math
import random
from datetime import datetime, timezone
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable


class BanditContractError(ValueError):
    pass


@dataclass(frozen=True)
class BanditDecision:
    playbook_id: str
    parameter: str
    arm: str
    value: float
    explored: bool
    sequence: int
    tenant_id: str = ""
    env: str = "sim"
    run_id: str = ""
    occurred_at: str = ""

    def as_fact(self) -> dict[str, Any]:
        return {
            "kind": "bandit.decision", "playbook_id": self.playbook_id,
            "parameter": self.parameter, "arm": self.arm,
            "value": self.value, "explored": self.explored,
            "sequence": self.sequence,
            "tenant_id": self.tenant_id, "env": self.env,
            "run_id": self.run_id, "occurred_at": self.occurred_at,
        }


@dataclass(frozen=True)
class BanditObservation:
    decision: BanditDecision
    reward: float
    success: bool = True
    observed_at: str = ""

    def as_fact(self) -> dict[str, Any]:
        return {**self.decision.as_fact(), "kind": "bandit.observation",
                "reward": self.reward, "success": self.success,
                "observed_at": self.observed_at or self.decision.occurred_at}


@dataclass
class _Arm:
    value: float
    count: int = 0
    ewma: float = 0.0


class ThresholdBandit:
    """一个剧本一个数值参数的 epsilon-greedy + EWMA bandit。

    ``arms`` 是离散候选值，故每一个建议天然受 SearchSpace 的闭区间约束。
    ``fact_sink`` 只接收不可变字典，不要求 Redis/数据库，使 sim 和生产可以
    使用同一实现。
    """

    def __init__(self, *, playbook_id: str, parameter: str = "threshold",
                 arms: Iterable[float], epsilon: float = 0.05,
                 ewma_alpha: float = 0.25, seed: int | None = None,
                 fact_sink: Callable[[dict[str, Any]], None] | None = None,
                 tenant_id: str = "", env: str = "sim", run_id: str = ""):
        values = tuple(float(v) for v in arms)
        if not playbook_id or not parameter:
            raise BanditContractError("playbook_id and parameter are required")
        if not values or any(not math.isfinite(v) for v in values):
            raise BanditContractError("arms must contain finite values")
        if len(set(values)) != len(values):
            raise BanditContractError("bandit arms must be unique")
        if not 0 <= epsilon <= 1 or not 0 < ewma_alpha <= 1:
            raise BanditContractError("epsilon must be [0,1], alpha must be (0,1]")
        if env not in {"sim", "prod"}:
            raise BanditContractError("env must be sim or prod")
        # A fact without all four lineage dimensions cannot be safely joined
        # back to a replay window.  The old empty defaults made it possible to
        # emit globally-ambiguous decisions/observations.
        if not tenant_id or not run_id:
            raise BanditContractError(
                "tenant_id and run_id are required for bandit fact lineage")
        self.playbook_id, self.parameter = playbook_id, parameter
        self.epsilon, self.ewma_alpha = epsilon, ewma_alpha
        self._arms = {str(v): _Arm(v) for v in values}
        self._rng = random.Random(seed)
        self._seq = 0
        self.observations: list[BanditObservation] = []
        self._sink = fact_sink
        self._tenant_id, self._env, self._run_id = tenant_id, env, run_id

    @property
    def arms(self) -> tuple[float, ...]:
        return tuple(a.value for a in self._arms.values())

    def choose(self) -> BanditDecision:
        self._seq += 1
        untried = [a for a in self._arms.values() if a.count == 0]
        explore = bool(untried) or self._rng.random() < self.epsilon
        if untried:
            arm = untried[0]
        elif explore:
            arm = self._rng.choice(tuple(self._arms.values()))
        else:
            arm = max(self._arms.values(), key=lambda a: (a.ewma, -a.count))
        decision = BanditDecision(self.playbook_id, self.parameter,
                                  str(arm.value), arm.value, explore,
                                  self._seq, tenant_id=self._tenant_id,
                                  env=self._env, run_id=self._run_id,
                                  occurred_at=datetime.now(timezone.utc).isoformat())
        if self._sink:
            self._sink(decision.as_fact())
        return decision

    def observe(self, decision: BanditDecision, reward: float, *,
                success: bool = True) -> BanditObservation:
        if decision.playbook_id != self.playbook_id or decision.parameter != self.parameter:
            raise BanditContractError("decision belongs to another bandit")
        if (decision.tenant_id != self._tenant_id or
                decision.env != self._env or decision.run_id != self._run_id or
                not decision.occurred_at):
            raise BanditContractError(
                "decision lineage does not match this bandit run")
        if not math.isfinite(float(reward)):
            raise BanditContractError("reward must be finite")
        arm = self._arms.get(decision.arm)
        if arm is None:
            raise BanditContractError(f"unknown arm {decision.arm!r}")
        arm.count += 1
        arm.ewma = (float(reward) if arm.count == 1 else
                    self.ewma_alpha * float(reward) +
                    (1 - self.ewma_alpha) * arm.ewma)
        obs = BanditObservation(
            decision, float(reward), bool(success),
            observed_at=datetime.now(timezone.utc).isoformat())
        self.observations.append(obs)
        if self._sink:
            self._sink(obs.as_fact())
        return obs

    def state(self) -> dict[str, dict[str, float | int]]:
        return {k: {"value": a.value, "count": a.count, "ewma": a.ewma}
                for k, a in self._arms.items()}


PlaybookThresholdBandit = ThresholdBandit
