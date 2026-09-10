"""ReAct 引擎的生产影子评估（feature-flag 门控，`settings.LOOP_ENGINE_SHADOW_ENABLED`）。

只在开关打开、且一个 Run 即将正常完成（无 pending tool_calls）时触发：用
真实模型对同一段历史做一次独立回放，与本次 Run 实际做的事对比、记日志。

**不影响任何实际响应**：不写 Run/RunState/Message 等生产表，失败/超时
一律吞掉不外抛——影子评估本身出问题绝不能拖累或打断真实的 agent 执行。
这是引擎接入生产前的验证步骤，不是替换；真正切换执行路径是后续独立的
决策，需要看过这里积累的对比数据后再做（见 `agent.engine.loop.replay`）。
"""
from __future__ import annotations

import asyncio
import logging

from agent.engine.loop.react import ModelTurn, ToolCallRequest
from agent.engine.loop.replay import replay_run

log = logging.getLogger("shadow-eval")

_TIMEOUT_SECONDS = 45.0


def _model_caller_from_router(tenant_id: str, tenant_token: str, model: str):
    """把 model_router 包成 replay.py 要的 ``ModelCaller`` 协议——只读补全
    调用。置信度只是展示用的粗估（无 tool_calls 视为「已给出结论」记 1.0，
    否则记 0.0），不参与真实的终止判据——回放本身复用的是 ReActStrategy
    默认的三重终止条件。
    """
    from agent.llm_runtime.model_router import ModelRouter
    router = ModelRouter.get()

    async def _call(messages, tools):
        result = await router.chat(
            model, list(messages), list(tools) or None,
            tenant_id=tenant_id, tenant_token=tenant_token)
        tool_calls = tuple(
            ToolCallRequest(id=tc.id, name=tc.name, args=tc.args)
            for tc in result.tool_calls)
        confidence = 0.0 if tool_calls else 1.0
        return ModelTurn(content=result.content or "", tool_calls=tool_calls,
                         confidence=confidence, cost_usd=result.cost_usd)

    return _call


async def shadow_evaluate_run(*, tenant_id: str, run_id: str,
                              history: list[dict], tools: list[dict],
                              model: str, tenant_token: str) -> None:
    """Fire-and-forget 语义的调用方约定：本函数自己兜底全部异常与超时，
    调用方不需要（也不应该）再包一层 try/except。"""
    try:
        caller = _model_caller_from_router(tenant_id, tenant_token, model)
        comparison = await asyncio.wait_for(
            replay_run(run_id=run_id, history=history, tools=tuple(tools),
                      model_caller=caller),
            timeout=_TIMEOUT_SECONDS)
        log.info(
            "shadow_eval run=%s tenant=%s turns_diff=%s tool_calls_diff=%s "
            "baseline_tools=%s new_tools=%s cost_usd=%.4f",
            run_id, tenant_id, comparison.turns_diff,
            comparison.tool_calls_diff, comparison.baseline_tool_calls,
            comparison.new_tool_calls, comparison.new_result.cost_usd_spent)
    except Exception:  # noqa: BLE001 —— 影子评估的任何失败都不能外抛
        log.warning("shadow_eval failed for run=%s (non-fatal)", run_id,
                   exc_info=True)
