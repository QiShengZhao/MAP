"""ReAct 策略的离线回放验证——生产接入前必经的验证步骤，零生产风险。

不写任何表、不执行真实工具（用只记录不执行的 ``InertToolExecutor``），
全程只读历史 ``RunState.history``（与 runner.py 用的同一份消息格式）+
一次只读的模型补全调用。**这不是把新引擎接入生产**，是接入前必须先做的
验证：新策略的决策路径（多少轮、调了哪些工具、什么时候停）和旧 runner
当时的实际行为差多少。只有这一步的对比报告支持「值得继续做 shadow-run」
的结论，才有理由再往下碰 runner.py 本身。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from agent.engine.harness.context import AssembledContext
from agent.engine.loop.react import ModelCaller, ReActResult, ReActStrategy
from agent.engine.loop.termination import TerminationPolicy


@dataclass(frozen=True)
class RecordedToolCall:
    name: str
    args: dict


class InertToolExecutor:
    """记录调用请求但**不真的执行**——回放的核心安全边界。返回的结果
    明确标注「未执行」，避免下游代码误把它当真实工具结果使用。"""

    def __init__(self) -> None:
        self.calls: list[RecordedToolCall] = []

    async def __call__(self, name: str, args: dict) -> Any:
        self.calls.append(RecordedToolCall(name=name, args=args))
        return {"_replay": True, "_executed": False,
               "note": "tool not executed during offline replay"}


@dataclass(frozen=True)
class ReplayComparison:
    run_id: str
    baseline_turns: int
    baseline_tool_calls: tuple[str, ...]
    baseline_final_content: str
    new_result: ReActResult
    new_tool_calls: tuple[str, ...]
    turns_diff: int
    # 对称差：旧轨迹调过但新策略没调、或新策略调了但旧轨迹没有的工具名
    tool_calls_diff: tuple[str, ...] = field(default_factory=tuple)


def _extract_baseline(history: list[dict]) -> tuple[int, tuple[str, ...], str]:
    """从历史消息里提取「旧 runner 实际做了什么」的三个可比指标：
    轮数（发起过 tool_calls 的 assistant 消息数）、调用过的工具名、
    最终一条纯文本回复。"""
    turns = sum(1 for m in history if m.get("role") == "assistant"
               and m.get("tool_calls"))
    tool_names = tuple(
        tc["function"]["name"] for m in history if m.get("tool_calls")
        for tc in m["tool_calls"])
    final = next((m.get("content") or "" for m in reversed(history)
                 if m.get("role") == "assistant" and not m.get("tool_calls")),
                "")
    return turns, tool_names, final


def _history_prefix(history: list[dict]) -> list[dict]:
    """只取到最后一条 system/user 消息为止的前缀，作为新策略的独立起点——
    不能把旧策略的 assistant 决策也喂给新策略，那样比较的是「抄作业」，
    不是「两套策略各自面对同一处境时的独立决策」。"""
    cutoff = next((i for i in range(len(history) - 1, -1, -1)
                  if history[i].get("role") in ("system", "user")), -1)
    return history[:cutoff + 1] if cutoff >= 0 else list(history)


async def replay_run(*, run_id: str, history: list[dict],
                     tools: tuple[dict, ...], model_caller: ModelCaller,
                     policy: TerminationPolicy | None = None
                     ) -> ReplayComparison:
    """对一个历史 run 做一次回放对比。``history`` 是从 ``RunState.history``
    读出的原始消息数组（已发生的事实，只读，不落库）。"""
    baseline_turns, baseline_tools, baseline_final = _extract_baseline(history)
    prefix = _history_prefix(history)

    executor = InertToolExecutor()
    strategy = ReActStrategy(model_caller, executor, policy=policy)
    context = AssembledContext(messages=tuple(prefix), included_memory_ids=(),
                               dropped_memory_ids=(), token_estimate=0,
                               truncated=False)
    result = await strategy.run(context=context, tools=tools)
    new_tools = tuple(c.name for c in executor.calls)

    return ReplayComparison(
        run_id=run_id, baseline_turns=baseline_turns,
        baseline_tool_calls=baseline_tools,
        baseline_final_content=baseline_final,
        new_result=result, new_tool_calls=new_tools,
        turns_diff=result.turns - baseline_turns,
        tool_calls_diff=tuple(sorted(
            set(baseline_tools).symmetric_difference(new_tools))))


async def load_run_history(db, run_id: str) -> list[dict] | None:
    """从 ``run_states`` 读历史消息轨迹——与 runner.py 用的同一份数据，
    不重新发明重建逻辑。找不到该 run 返回 None（run 已完成清理，或
    run_id 不存在），调用方据此跳过而非报错。

    只读查询，不在本模块内做任何写操作——保持这个模块对生产数据零副作用。
    """
    from agent.domain.models import RunState
    state = await db.get(RunState, run_id)
    if state is None:
        return None
    return list(state.history or [])
