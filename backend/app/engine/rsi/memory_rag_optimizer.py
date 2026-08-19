"""Memory/RAG 检索 k/阈值窄通路（3C5-3）。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable


@dataclass(frozen=True)
class RetrievalReplay:
    retrieved_scores: tuple[float, ...]
    relevant_ids: frozenset[str] = frozenset()
    retrieved_ids: tuple[str, ...] = ()
    reward: float = 0.0


@dataclass(frozen=True)
class RetrievalCandidate:
    k: int
    threshold: float
    score: float
    replay_count: int


class MemoryRAGOptimizer:
    def replay(self, rows: Iterable[RetrievalReplay], *, ks: Iterable[int],
               thresholds: Iterable[float]) -> tuple[RetrievalCandidate, ...]:
        rows, ks, thresholds = tuple(rows), tuple(int(k) for k in ks), tuple(float(t) for t in thresholds)
        if not rows or not ks or not thresholds:
            raise ValueError("retrieval replay requires rows, k and thresholds")
        out = []
        for k in ks:
            if k < 1:
                raise ValueError("retrieval k must be >= 1")
            for threshold in thresholds:
                if not 0 <= threshold <= 1:
                    raise ValueError("retrieval threshold must be in [0,1]")
                scores = []
                for row in rows:
                    selected = [i for i, score in enumerate(row.retrieved_scores[:k])
                                if score >= threshold]
                    ids = set(row.retrieved_ids[i] for i in selected
                              if i < len(row.retrieved_ids))
                    precision = len(ids & set(row.relevant_ids)) / max(len(ids), 1)
                    recall = len(ids & set(row.relevant_ids)) / max(len(row.relevant_ids), 1)
                    scores.append(row.reward + (precision + recall) / 2)
                out.append(RetrievalCandidate(k, threshold, sum(scores) / len(scores), len(rows)))
        return tuple(sorted(out, key=lambda x: (-x.score, x.k, x.threshold)))

    def optimize(self, rows: Iterable[RetrievalReplay], *, ks: Iterable[int],
                 thresholds: Iterable[float]) -> RetrievalCandidate:
        return self.replay(rows, ks=ks, thresholds=thresholds)[0]


RetrievalOptimizer = MemoryRAGOptimizer
