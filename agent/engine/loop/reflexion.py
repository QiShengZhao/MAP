"""Reflexion 循环范式的真实实现（docs/phase2/plan.md §2.1）。

执行一次尝试 → 自我批判 → 不满意则把批判意见追加进上下文重试，直到
批判通过或达到重试上限。与 plan.md §2.1 提到的「Critic 节点」是同一个
思路的循环级实现：高风险动作执行前的强制自我批判是 Loop Engine 的另一
处应用，这里是循环范式本身的应用——批判不是可选的旁路，是决定「要不要
重来」的门。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from agent.engine.harness.context import AssembledContext
from agent.engine.loop.react import ModelCaller, ToolExecutor
from agent.engine.loop.strategy import LoopParadigm

_CRITIQUE_PROMPT = (
    "Critique your previous answer for correctness and completeness. "
    "Reply with 'GOOD' as the first word if it's acceptable, otherwise "
    "explain concretely what's wrong.")


@dataclass(frozen=True)
class ReflexionResult:
    final_content: str
    attempts: int
    reflections: tuple[str, ...]
    accepted: bool          # 是否在达到 max_reflections 前被批判通过
    history: tuple[dict, ...]
    cost_usd_spent: float


class ReflexionStrategy:
    """``critic_caller`` 缺省复用 ``model_caller``（同一个模型自我批判）；
    传入不同的 caller 可以让批判用更强/更便宜的另一个模型，与生成解耦。
    """

    paradigm = LoopParadigm.REFLEXION

    def __init__(self, model_caller: ModelCaller, tool_executor: ToolExecutor,
                critic_caller: ModelCaller | None = None,
                max_reflections: int = 2):
        self._call_model = model_caller
        self._exec_tool = tool_executor
        self._critic = critic_caller or model_caller
        self._max_reflections = max_reflections

    async def _attempt(self, history: list[dict],
                       tools: tuple[dict, ...]) -> tuple[str, list[dict], float]:
        """单次尝试：一次模型调用，若有 tool_calls 则执行后再收尾一次。
        不做 ReAct 式的多轮自适应——Reflexion 的「多轮」体现在
        尝试之间，不是尝试内部。"""
        history = list(history)
        turn = await self._call_model(tuple(history), tools)
        cost = turn.cost_usd
        if turn.tool_calls:
            history.append({
                "role": "assistant", "content": turn.content or None,
                "tool_calls": [
                    {"id": tc.id, "type": "function",
                     "function": {"name": tc.name, "arguments": tc.args}}
                    for tc in turn.tool_calls]})
            for tc in turn.tool_calls:
                output = await self._exec_tool(tc.name, tc.args)
                history.append({"role": "tool", "tool_call_id": tc.id,
                               "content": str(output)})
            final = await self._call_model(tuple(history), tools)
            cost += final.cost_usd
            content = final.content
        else:
            content = turn.content
        history.append({"role": "assistant", "content": content})
        return content, history, cost

    async def run(self, *, context: AssembledContext,
                 tools: tuple[dict, ...], budget: Any = None
                 ) -> ReflexionResult:
        history: list[dict] = list(context.messages)
        cost = 0.0
        reflections: list[str] = []

        for attempt in range(self._max_reflections + 1):
            content, history, attempt_cost = await self._attempt(
                history, tools)
            cost += attempt_cost

            critique = await self._critic(
                tuple(history) + ({"role": "user",
                                   "content": _CRITIQUE_PROMPT},), ())
            cost += critique.cost_usd
            reflections.append(critique.content)
            accepted = (critique.content or "").strip().upper().startswith(
                "GOOD")

            if accepted or attempt == self._max_reflections:
                return ReflexionResult(
                    final_content=content, attempts=attempt + 1,
                    reflections=tuple(reflections), accepted=accepted,
                    history=tuple(history), cost_usd_spent=cost)

            history.append({
                "role": "user",
                "content": f"Self-critique: {critique.content}\n"
                          "Please try again, addressing the critique."})

        # 理论不可达（循环体内每个分支都 return），仅为类型检查器满意
        raise AssertionError("unreachable")
