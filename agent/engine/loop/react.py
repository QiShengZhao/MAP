"""ReAct 循环范式的真实实现（docs/phase2/plan.md §2.1）。

依赖全部通过参数注入（``ModelCaller``/``ToolExecutor``），不 import
model_router / 工具注册表——这样能完全脱离生产环境用假依赖跑通全部分支。
这也是它暂不接线到 runner.py 的原因：接线是把这里验证过的策略换上生产
依赖，而不是重新设计一遍循环；换依赖前，策略本身要先在这里被测试跑穿。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from agent.engine.harness.context import AssembledContext
from agent.engine.loop.strategy import LoopParadigm
from agent.engine.loop.termination import (TerminationPolicy, TerminationState,
                                         evaluate)


@dataclass(frozen=True)
class ToolCallRequest:
    id: str
    name: str
    args: dict


@dataclass(frozen=True)
class ModelTurn:
    """一次模型调用的结果。不复用 ``model_router.ModelResult``——那个形状
    绑定了 provider/usage 等生产细节，这层要对生产依赖保持零耦合。"""

    content: str = ""
    tool_calls: tuple[ToolCallRequest, ...] = ()
    confidence: float = 0.0
    cost_usd: float = 0.0


class ModelCaller(Protocol):
    async def __call__(self, messages: tuple[dict, ...],
                       tools: tuple[dict, ...]) -> ModelTurn: ...


class ToolExecutor(Protocol):
    async def __call__(self, name: str, args: dict) -> Any: ...


@dataclass(frozen=True)
class ReActResult:
    final_content: str
    turns: int
    history: tuple[dict, ...]
    stop_reason: str
    cost_usd_spent: float


class ReActStrategy:
    """想一步、做一步：调模型 → 有 tool_calls 就执行并把结果喂回去 →
    重复，直到无 tool_calls 或触发 ``loop.termination`` 的三重终止条件。
    """

    paradigm = LoopParadigm.REACT

    def __init__(self, model_caller: ModelCaller, tool_executor: ToolExecutor,
                policy: TerminationPolicy | None = None):
        self._call_model = model_caller
        self._exec_tool = tool_executor
        self._policy = policy or TerminationPolicy()

    async def run(self, *, context: AssembledContext,
                 tools: tuple[dict, ...], budget: Any = None) -> ReActResult:
        history: list[dict] = list(context.messages)
        cost_spent = 0.0
        gains: list[float] = []
        last_confidence = 0.0
        turn = 0
        stop_reason = "max_turns"
        final_content = ""

        while True:
            if turn > 0:
                state = TerminationState(
                    turn=turn, confidence=last_confidence,
                    cost_usd_spent=cost_spent,
                    marginal_gain_history=tuple(gains))
                decision = evaluate(state, self._policy)
                if decision.should_stop:
                    stop_reason = decision.reason
                    break

            result = await self._call_model(tuple(history), tools)
            cost_spent += result.cost_usd
            gains.append(max(0.0, result.confidence - last_confidence))
            last_confidence = result.confidence
            final_content = result.content

            if not result.tool_calls:
                history.append({"role": "assistant",
                               "content": result.content})
                stop_reason = "no_tool_calls"
                break

            history.append({
                "role": "assistant", "content": result.content or None,
                "tool_calls": [
                    {"id": tc.id, "type": "function",
                     "function": {"name": tc.name, "arguments": tc.args}}
                    for tc in result.tool_calls]})
            for tc in result.tool_calls:
                output = await self._exec_tool(tc.name, tc.args)
                history.append({"role": "tool", "tool_call_id": tc.id,
                               "content": str(output)})
            turn += 1

        return ReActResult(final_content=final_content, turns=turn,
                           history=tuple(history), stop_reason=stop_reason,
                           cost_usd_spent=cost_spent)
