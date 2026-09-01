"""Model Router 离线优化器（3C4-2）。"""
from __future__ import annotations

import math
import json
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from agent.engine.contracts import EvalSuite
from agent.engine.eval.change_gate import (ChangeDescriptor, ChangeType,
                                         ChangeGateReport, gate_change)
from agent.engine.eval.runner import Decider
from agent.engine.rsi.levels import SelfImproveLevel
from agent.engine.rsi.optimization_job import (CandidateEvaluation,
                                             HumanConfirmation,
                                             OptimizationCandidate,
                                             OptimizationJob,
                                             OptimizationObjective,
                                             SearchSpace)


@dataclass(frozen=True)
class ModelCallFact:
    provider: str
    model: str
    success: bool
    latency_ms: float = 0.0
    cost_usd: float = 0.0
    reward: float = 0.0
    run_id: str = ""

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> "ModelCallFact":
        p = row.get("provider") or row.get("model_provider") or ""
        m = row.get("model") or ""
        return cls(str(p), str(m), bool(row.get("success", True)),
                   float(row.get("latency_ms") or 0),
                   float(row.get("cost_usd") or 0),
                   float(row.get("reward") or 0), str(row.get("run_id") or ""))


@dataclass(frozen=True)
class RoutingCandidate:
    weights: dict[str, float]
    objective: float
    evaluated_calls: int
    replay_source: str = "fact_model_calls"
    # Route-weighted observables are retained with the candidate so a replay
    # can be audited (and not reduced to an opaque scalar).  In particular,
    # changing weights must change the aggregated reward, cost and latency.
    aggregate: dict[str, float] | None = None

    @property
    def reward(self) -> float:
        return float((self.aggregate or {}).get("reward", 0.0))

    @property
    def cost_usd(self) -> float:
        return float((self.aggregate or {}).get("cost_usd", 0.0))

    @property
    def latency_ms(self) -> float:
        return float((self.aggregate or {}).get("latency_ms", 0.0))


class ModelRouterOfflineOptimizer:
    """从历史 fact_model_calls 搜索 provider 权重。

    候选只描述策略；``apply`` 必须显式传 gate，防止离线回放直接切生产。
    真正 serving 由外层 ``app.infra.model_route_rollout`` 持久化，且额外要求
    ``HumanConfirmation`` 审计以满足 applied candidate 的存储不变量。
    """

    def __init__(self, *, failure_penalty: float = 1.0,
                 latency_penalty: float = 0.001,
                 cost_penalty: float = 1.0):
        for name, value in (("failure_penalty", failure_penalty),
                            ("latency_penalty", latency_penalty),
                            ("cost_penalty", cost_penalty)):
            if not math.isfinite(value) or value < 0:
                raise ValueError(f"{name} must be finite and non-negative")
        self.failure_penalty = failure_penalty
        self.latency_penalty = latency_penalty
        self.cost_penalty = cost_penalty

    @staticmethod
    def _weight_score(fact: ModelCallFact, weight: float, *,
                      failure_penalty: float, latency_penalty: float,
                      cost_penalty: float) -> float:
        return (fact.reward * weight -
                (0 if fact.success else failure_penalty) -
                latency_penalty * fact.latency_ms -
                cost_penalty * fact.cost_usd)

    def search(self, facts: Iterable[ModelCallFact | Mapping[str, Any]],
               *, candidate_weights: Iterable[Mapping[str, float]] | None = None,
               ) -> RoutingCandidate:
        rows = tuple(f if isinstance(f, ModelCallFact) else ModelCallFact.from_row(f)
                     for f in facts)
        if not rows:
            raise ValueError("fact_model_calls replay requires at least one row")
        providers = sorted({f.provider for f in rows if f.provider})
        if not providers:
            raise ValueError("fact_model_calls rows have no provider")
        grids = tuple(candidate_weights or ({p: 1.0 for p in providers},))
        # Replay first builds an empirical utility per provider.  Candidate
        # weights then choose a *mixture* of those provider distributions;
        # multiplying each raw row by its provider weight would make latency
        # and failure penalties independent of the route and is not a replay.
        by_provider: dict[str, list[float]] = {p: [] for p in providers}
        for fact in rows:
            by_provider[fact.provider].append(self._weight_score(
                fact, 1.0, failure_penalty=self.failure_penalty,
                latency_penalty=self.latency_penalty,
                cost_penalty=self.cost_penalty))
        provider_utility = {p: sum(vals) / len(vals)
                            for p, vals in by_provider.items()}
        candidates = []
        for raw in grids:
            unknown = set(raw) - set(providers)
            if unknown:
                raise ValueError(
                    f"routing weights contain unknown provider(s): {sorted(unknown)}")
            weights = {p: float(raw.get(p, 0.0)) for p in providers}
            if any(not math.isfinite(v) or v < 0 for v in weights.values()) or not any(weights.values()):
                raise ValueError("routing weights must be finite, non-negative and non-zero")
            total = sum(weights.values())
            weights = {p: v / total for p, v in weights.items()}
            aggregate = {
                "reward": sum(weights[p] * sum(f.reward for f in rows
                                               if f.provider == p) /
                                len(by_provider[p]) for p in providers),
                "cost_usd": sum(weights[p] * sum(f.cost_usd for f in rows
                                                  if f.provider == p) /
                                 len(by_provider[p]) for p in providers),
                "latency_ms": sum(weights[p] * sum(f.latency_ms for f in rows
                                                    if f.provider == p) /
                                   len(by_provider[p]) for p in providers),
                "failure_rate": sum(
                    weights[p] * sum(not f.success for f in rows
                                     if f.provider == p) / len(by_provider[p])
                    for p in providers),
            }
            score = (aggregate["reward"] -
                     self.failure_penalty * aggregate["failure_rate"] -
                     self.latency_penalty * aggregate["latency_ms"] -
                     self.cost_penalty * aggregate["cost_usd"])
            candidates.append(RoutingCandidate(weights, score, len(rows),
                                               aggregate=aggregate))
        best = max(candidates, key=lambda c: c.objective)
        return best

    @staticmethod
    def apply(candidate: RoutingCandidate, *, gate_report: ChangeGateReport):
        """Apply only with the real report returned by ``gate_change``.

        The route table mutation remains an outer infrastructure concern
        implemented by ``app.infra.model_route_rollout``; this method is the
        engine-side fail-closed evidence check.
        """
        if not isinstance(gate_report, ChangeGateReport) \
                or not gate_report.approved:
            raise PermissionError("routing candidate rejected by change gate")
        return dict(candidate.weights)

    async def gate_candidate(self, *, job_id: str, target: str,
                             candidate: RoutingCandidate, suite: EvalSuite,
                             decider: Decider, human_approved: bool = False,
                             confirmation: HumanConfirmation | None = None,
                             registry=None, policy=None) -> OptimizationJob:
        """Route an offline candidate through the canonical ``gate_change``.

        A callback returning ``True`` is deliberately not accepted here: model
        changes must produce a real ``ChangeGateReport`` and therefore be
        auditable by the shared OptimizationJob lifecycle.
        """
        if not target:
            raise ValueError("route target is required")
        encoded = json.dumps(candidate.weights, sort_keys=True, separators=(",", ":"))
        space = SearchSpace(choices={"route_weights": (encoded,)})
        descriptor = ChangeDescriptor(
            change_type=ChangeType.MODEL, rsi_level=SelfImproveLevel.L_A,
            target=target, description="offline model-router weight search")
        opt_candidate = OptimizationCandidate(
            candidate_id=f"{target}:{encoded}", descriptor=descriptor,
            search_space=space, params={"route_weights": encoded},
            payload={"weights": dict(candidate.weights),
                     "objective": candidate.objective})
        job = OptimizationJob(
            job_id=job_id, kind="l_a_model_route",
            objective=OptimizationObjective(metric="route_objective",
                                             direction="maximize"),
            search_space=space)
        job.start_search()
        job.add_candidate(opt_candidate)
        report = await gate_change(
            descriptor, suite, decider,
            human_approved=human_approved or confirmation is not None,
            registry=registry, policy=policy)
        if not report.approved:
            job.record_failure(opt_candidate.candidate_id, report.reason)
            job.mark_evaluated()
            job.close()
            return job
        job.record_evaluation(opt_candidate.candidate_id,
                              CandidateEvaluation(score=candidate.objective,
                                                  reward=0.0))
        job.mark_evaluated()
        job.rank()
        job.mark_applied(opt_candidate.candidate_id, gate_report=report,
                         confirmation=confirmation)
        job.close()
        return job


ModelRouterOptimizer = ModelRouterOfflineOptimizer
