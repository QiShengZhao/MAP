"""engine/loop/react.py：ReAct 策略的真实循环逻辑（用假依赖跑穿全部分支）。"""
import pytest

from agent.engine.harness.context import AssembledContext
from agent.engine.loop.react import (ModelTurn, ReActStrategy, ToolCallRequest)
from agent.engine.loop.termination import TerminationPolicy

pytestmark = pytest.mark.asyncio


def _context():
    return AssembledContext(messages=({"role": "system", "content": "s"},),
                            included_memory_ids=(), dropped_memory_ids=(),
                            token_estimate=1, truncated=False)


async def test_stops_immediately_when_model_has_no_tool_calls():
    async def caller(messages, tools):
        return ModelTurn(content="final answer", confidence=0.9)

    async def executor(name, args):
        raise AssertionError("should never be called")

    strategy = ReActStrategy(caller, executor)
    result = await strategy.run(context=_context(), tools=())
    assert result.stop_reason == "no_tool_calls"
    assert result.turns == 0
    assert result.final_content == "final answer"
    assert result.history[-1]["content"] == "final answer"


async def test_executes_tool_call_and_feeds_result_back():
    calls = {"n": 0}
    executed = []

    async def caller(messages, tools):
        calls["n"] += 1
        if calls["n"] == 1:
            return ModelTurn(
                content="", confidence=0.3,
                tool_calls=(ToolCallRequest(id="c1", name="commerce.pricing.set",
                                            args={"delta_pct": 5}),))
        return ModelTurn(content="done", confidence=0.9)

    async def executor(name, args):
        executed.append((name, args))
        return {"ok": True}

    strategy = ReActStrategy(caller, executor)
    result = await strategy.run(context=_context(), tools=())
    assert executed == [("commerce.pricing.set", {"delta_pct": 5})]
    assert result.stop_reason == "no_tool_calls"
    assert result.turns == 1
    assert any(m.get("role") == "tool" for m in result.history)


async def test_stops_on_cost_exceeded_even_with_pending_tool_calls():
    async def caller(messages, tools):
        return ModelTurn(
            content="", confidence=0.1, cost_usd=1.0,
            tool_calls=(ToolCallRequest(id="c", name="t", args={}),))

    async def executor(name, args):
        return "ok"

    strategy = ReActStrategy(caller, executor,
                             policy=TerminationPolicy(max_cost_usd=2.5))
    result = await strategy.run(context=_context(), tools=())
    assert result.stop_reason == "cost_exceeded"
    assert result.cost_usd_spent >= 2.5


async def test_stops_on_confidence_reached():
    async def caller(messages, tools):
        return ModelTurn(
            content="", confidence=0.95,
            tool_calls=(ToolCallRequest(id="c", name="t", args={}),))

    async def executor(name, args):
        return "ok"

    strategy = ReActStrategy(
        caller, executor,
        policy=TerminationPolicy(confidence_threshold=0.9))
    result = await strategy.run(context=_context(), tools=())
    assert result.stop_reason == "confidence_reached"


async def test_stops_on_max_turns_as_backstop():
    async def caller(messages, tools):
        return ModelTurn(
            content="", confidence=0.0,
            tool_calls=(ToolCallRequest(id="c", name="t", args={}),))

    async def executor(name, args):
        return "ok"

    strategy = ReActStrategy(caller, executor,
                             policy=TerminationPolicy(max_turns=3))
    result = await strategy.run(context=_context(), tools=())
    assert result.stop_reason == "max_turns"
    assert result.turns == 3
