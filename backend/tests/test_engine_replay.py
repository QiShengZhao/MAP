"""engine/loop/replay.py：离线回放对比（零生产风险验证）。"""
import pytest

from agent.engine.loop.react import ModelTurn, ToolCallRequest
from agent.engine.loop.replay import InertToolExecutor, replay_run

pytestmark = pytest.mark.asyncio


def _baseline_history():
    """模拟一个历史 run：用户问价格建议，assistant 调了一次定价工具后
    给出最终回复——即"旧 runner 当时实际做的事"。"""
    return [
        {"role": "system", "content": "You are a pricing agent."},
        {"role": "user", "content": "margin is low, what should I do?"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "call_1", "type": "function",
             "function": {"name": "commerce.pricing.set",
                         "arguments": {"delta_pct": 5}}}]},
        {"role": "tool", "tool_call_id": "call_1", "content": "{'ok': true}"},
        {"role": "assistant", "content": "Raised price by 5%."},
    ]


async def test_replay_reproduces_same_tool_when_strategy_agrees():
    async def caller(messages, tools):
        # 第一轮决定调价，第二轮给出结论——与 baseline 走向一致
        has_tool_result = any(m.get("role") == "tool" for m in messages)
        if has_tool_result:
            return ModelTurn(content="Raised price by 5%.", confidence=0.9)
        return ModelTurn(
            content="", confidence=0.4,
            tool_calls=(ToolCallRequest(id="c1", name="commerce.pricing.set",
                                        args={"delta_pct": 5}),))

    result = await replay_run(run_id="run-1", history=_baseline_history(),
                              tools=(), model_caller=caller)
    assert result.baseline_turns == 1
    assert result.baseline_tool_calls == ("commerce.pricing.set",)
    assert result.new_tool_calls == ("commerce.pricing.set",)
    assert result.turns_diff == 0
    assert result.tool_calls_diff == ()  # 完全一致


async def test_replay_flags_divergence_when_strategy_picks_different_tool():
    async def caller(messages, tools):
        has_tool_result = any(m.get("role") == "tool" for m in messages)
        if has_tool_result:
            return ModelTurn(content="Adjusted instead.", confidence=0.9)
        return ModelTurn(
            content="", confidence=0.4,
            tool_calls=(ToolCallRequest(id="c1", name="commerce.pricing.hold",
                                        args={}),))

    result = await replay_run(run_id="run-2", history=_baseline_history(),
                              tools=(), model_caller=caller)
    assert result.new_tool_calls == ("commerce.pricing.hold",)
    assert set(result.tool_calls_diff) == {
        "commerce.pricing.set", "commerce.pricing.hold"}


async def test_inert_tool_executor_never_executes_records_only():
    executor = InertToolExecutor()
    output = await executor("commerce.pricing.set", {"delta_pct": 99})
    assert output["_executed"] is False
    assert executor.calls[0].name == "commerce.pricing.set"
    assert executor.calls[0].args == {"delta_pct": 99}


async def test_replay_uses_prefix_before_last_user_message_not_old_decisions():
    seen_messages = []

    async def caller(messages, tools):
        seen_messages.append(messages)
        return ModelTurn(content="ok", confidence=0.9)

    await replay_run(run_id="run-3", history=_baseline_history(), tools=(),
                     model_caller=caller)
    # 新策略看到的第一次调用不应包含旧策略的 assistant/tool 消息
    first_call_roles = [m["role"] for m in seen_messages[0]]
    assert first_call_roles == ["system", "user"]
