"""Context 预算/排序参数的离线回放优化（3C5-2）。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from agent.engine.harness.context import (ContextBudget, ContextMaterial,
                                        DefaultContextStrategy)


@dataclass(frozen=True)
class ContextReplay:
    material: ContextMaterial
    expected_memory_ids: tuple[str, ...] = ()
    reward: float = 0.0


@dataclass(frozen=True)
class ContextCandidate:
    max_tokens: int
    score: float
    replay_count: int


class ContextOptimizer:
    def __init__(self, strategy=None):
        self.strategy = strategy or DefaultContextStrategy()

    def replay(self, rows: Iterable[ContextReplay], *, budgets: Iterable[int]) -> tuple[ContextCandidate, ...]:
        rows, budgets = tuple(rows), tuple(int(b) for b in budgets)
        if not rows or not budgets:
            raise ValueError("context replay requires rows and budgets")
        out = []
        for budget in budgets:
            if budget <= 0:
                raise ValueError("context budget must be positive")
            scores = []
            for row in rows:
                assembled = self.strategy.assemble(row.material, ContextBudget(budget))
                overlap = (len(set(assembled.included_memory_ids) & set(row.expected_memory_ids)) /
                           max(len(set(row.expected_memory_ids)), 1))
                scores.append(row.reward + overlap - (0.1 if assembled.truncated else 0))
            out.append(ContextCandidate(budget, sum(scores) / len(scores), len(rows)))
        return tuple(sorted(out, key=lambda x: (-x.score, x.max_tokens)))

    def optimize(self, rows: Iterable[ContextReplay], *, budgets: Iterable[int]) -> ContextCandidate:
        return self.replay(rows, budgets=budgets)[0]
