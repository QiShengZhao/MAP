"""Debate 循环范式的真实实现（docs/phase2/plan.md §2.1）。

多路独立生成候选答案 + 一次仲裁调用选出胜者。候选**不执行工具**——
让 N 路候选各自真的调用工具会把副作用/成本放大 N 倍，且大多数候选注定
被淘汰，那些执行就是白白发生的；工具执行留给外层在拿到胜者后再做。
这是 Debate 与 ReAct/Plan-Execute 的关键差异：后两者的价值在「行动」，
Debate 的价值在「答案本身的自洽性/正确性」靠多数意见校准，行动是它
决出胜者之后的事，不在这个策略的职责内。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from agent.engine.harness.context import AssembledContext
from agent.engine.loop.react import ModelCaller, ToolExecutor
from agent.engine.loop.strategy import LoopParadigm


@dataclass(frozen=True)
class DebateResult:
    candidates: tuple[str, ...]
    candidate_confidences: tuple[float, ...]
    winner_index: int
    final_content: str
    cost_usd_spent: float


class DebateStrategy:
    paradigm = LoopParadigm.DEBATE

    def __init__(self, model_caller: ModelCaller, tool_executor: ToolExecutor,
                arbiter_caller: ModelCaller | None = None,
                n_candidates: int = 3):
        self._call_model = model_caller
        self._exec_tool = tool_executor  # 保留（协议一致性），本策略不使用
        self._arbiter = arbiter_caller or model_caller
        if n_candidates < 2:
            raise ValueError("debate needs at least 2 candidates")
        self._n = n_candidates

    async def run(self, *, context: AssembledContext,
                 tools: tuple[dict, ...], budget: Any = None
                 ) -> DebateResult:
        history = tuple(context.messages)
        cost = 0.0
        contents: list[str] = []
        confidences: list[float] = []
        for _ in range(self._n):
            turn = await self._call_model(history, tools)
            cost += turn.cost_usd
            contents.append(turn.content)
            confidences.append(turn.confidence)

        winner_index, arbiter_cost = await self._arbitrate(
            history, contents, confidences)
        cost += arbiter_cost
        return DebateResult(
            candidates=tuple(contents),
            candidate_confidences=tuple(confidences),
            winner_index=winner_index, final_content=contents[winner_index],
            cost_usd_spent=cost)

    async def _arbitrate(self, history: tuple[dict, ...],
                         contents: list[str],
                         confidences: list[float]) -> tuple[int, float]:
        prompt = "Candidates:\n" + "\n---\n".join(
            f"[{i}] {text}" for i, text in enumerate(contents))
        prompt += "\n\nReply with only the winning index number."
        turn = await self._arbiter(
            history + ({"role": "user", "content": prompt},), ())
        try:
            idx = int((turn.content or "").strip()[0])
        except (ValueError, IndexError):
            # 仲裁输出不可解析：退化为按置信度取胜者，而不是让整个策略失败——
            # 仲裁失败不该比"根本没跑仲裁"更糟。
            idx = max(range(len(contents)), key=lambda i: confidences[i])
        return max(0, min(idx, len(contents) - 1)), turn.cost_usd
