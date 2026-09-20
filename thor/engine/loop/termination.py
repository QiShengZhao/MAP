"""循环终止判据（docs/phase2/plan.md §2.1）：三重终止条件。

现状：``execution/runner.py`` 只有单一判据 ``max_turns``——遇到「已经够好
该停」或「再转没有意义」都会傻转到上限，浪费 token 也拖慢响应。这里把
判据本身独立成纯函数，不接线到 runner.py（Loop Engine 改造是批次F 的事）。
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class TerminationState:
    turn: int
    confidence: float                          # 当前答案的置信度 0-1
    cost_usd_spent: float
    marginal_gain_history: tuple[float, ...] = ()  # 近几轮置信度增量，最新在最后


@dataclass(frozen=True)
class TerminationPolicy:
    max_turns: int = 20
    confidence_threshold: float = 0.85
    max_cost_usd: float = 2.0
    marginal_gain_window: int = 3
    # 连续 window 轮置信度增量都低于此值即判定「再转也没用」
    marginal_gain_floor: float = 0.02


@dataclass(frozen=True)
class TerminationDecision:
    should_stop: bool
    reason: str = ""  # max_turns | confidence_reached | cost_exceeded | marginal_gain_decay


def evaluate(state: TerminationState,
            policy: TerminationPolicy) -> TerminationDecision:
    """哪个条件先满足就按哪个停，检查顺序即优先级：安全上限 → 达标 →
    超预算 → 边际收益衰减。"""
    if state.turn >= policy.max_turns:
        return TerminationDecision(True, "max_turns")
    if state.confidence >= policy.confidence_threshold:
        return TerminationDecision(True, "confidence_reached")
    if state.cost_usd_spent >= policy.max_cost_usd:
        return TerminationDecision(True, "cost_exceeded")
    recent = state.marginal_gain_history[-policy.marginal_gain_window:]
    if (len(recent) >= policy.marginal_gain_window
            and all(g < policy.marginal_gain_floor for g in recent)):
        return TerminationDecision(True, "marginal_gain_decay")
    return TerminationDecision(False)
