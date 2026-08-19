"""Plan-Execute 循环范式的真实实现（docs/phase2/plan.md §2.1）。

与 ReAct「想一步、做一步」相反：先让模型一次性给出完整计划（一轮里的
全部 tool_calls 视为计划），按顺序执行完，再用一次收尾调用产出最终结论。
适合步骤间彼此独立、不需要根据每一步的结果动态调整下一步该做什么的任务
——这类任务用 ReAct 每步都问一次模型纯属浪费。反过来，如果步骤之间确实
互相依赖（后一步要看前一步结果才能决定做什么），Plan-Execute 会因为
「计划已经定死」而做错，这正是它与 ReAct 该如何选型的分野。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from agent.engine.harness.context import AssembledContext
from agent.engine.loop.react import ModelCaller, ToolExecutor
from agent.engine.loop.strategy import LoopParadigm


@dataclass(frozen=True)
class PlanExecuteResult:
    plan: tuple[str, ...]          # 计划里的工具名，按执行顺序
    executed: tuple[str, ...]      # 实际执行成功的工具名
    final_content: str
    history: tuple[dict, ...]
    cost_usd_spent: float


class PlanExecuteStrategy:
    paradigm = LoopParadigm.PLAN_EXECUTE

    def __init__(self, model_caller: ModelCaller, tool_executor: ToolExecutor):
        self._call_model = model_caller
        self._exec_tool = tool_executor

    async def run(self, *, context: AssembledContext,
                 tools: tuple[dict, ...], budget: Any = None
                 ) -> PlanExecuteResult:
        history: list[dict] = list(context.messages)
        plan_turn = await self._call_model(tuple(history), tools)
        cost = plan_turn.cost_usd

        if not plan_turn.tool_calls:
            # 模型判断这个任务不需要工具，计划为空，直接是结论
            history.append({"role": "assistant", "content": plan_turn.content})
            return PlanExecuteResult(plan=(), executed=(),
                                     final_content=plan_turn.content,
                                     history=tuple(history),
                                     cost_usd_spent=cost)

        history.append({
            "role": "assistant", "content": plan_turn.content or None,
            "tool_calls": [
                {"id": tc.id, "type": "function",
                 "function": {"name": tc.name, "arguments": tc.args}}
                for tc in plan_turn.tool_calls]})

        executed: list[str] = []
        for tc in plan_turn.tool_calls:
            output = await self._exec_tool(tc.name, tc.args)
            history.append({"role": "tool", "tool_call_id": tc.id,
                           "content": str(output)})
            executed.append(tc.name)

        final_turn = await self._call_model(tuple(history), tools)
        cost += final_turn.cost_usd
        history.append({"role": "assistant", "content": final_turn.content})

        return PlanExecuteResult(
            plan=tuple(tc.name for tc in plan_turn.tool_calls),
            executed=tuple(executed), final_content=final_turn.content,
            history=tuple(history), cost_usd_spent=cost)
