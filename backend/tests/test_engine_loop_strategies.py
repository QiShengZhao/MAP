"""engine/loop/{plan_execute,reflexion,debate}.py：三个剩余循环范式的真实实现。"""
import pytest

from agent.engine.harness.context import AssembledContext
from agent.engine.loop.debate import DebateStrategy
from agent.engine.loop.plan_execute import PlanExecuteStrategy
from agent.engine.loop.react import ModelTurn, ToolCallRequest
from agent.engine.loop.reflexion import ReflexionStrategy

pytestmark = pytest.mark.asyncio


def _context():
    return AssembledContext(messages=({"role": "system", "content": "s"},),
                            included_memory_ids=(), dropped_memory_ids=(),
                            token_estimate=1, truncated=False)


# ---------- Plan-Execute ----------

async def test_plan_execute_runs_full_plan_then_finalizes():
    calls = {"n": 0}

    async def caller(messages, tools):
        calls["n"] += 1
        if calls["n"] == 1:
            return ModelTurn(content="", confidence=0.4, tool_calls=(
                ToolCallRequest(id="c1", name="step.one", args={}),
                ToolCallRequest(id="c2", name="step.two", args={})))
        return ModelTurn(content="both steps done", confidence=0.9)

    executed = []

    async def executor(name, args):
        executed.append(name)
        return "ok"

    result = await PlanExecuteStrategy(caller, executor).run(
        context=_context(), tools=())
    assert result.plan == ("step.one", "step.two")
    assert executed == ["step.one", "step.two"]
    assert result.final_content == "both steps done"
    assert calls["n"] == 2  # 一次出计划 + 一次收尾，不是每步都问模型


async def test_plan_execute_empty_plan_skips_execution():
    async def caller(messages, tools):
        return ModelTurn(content="no tools needed", confidence=0.9)

    async def executor(name, args):
        raise AssertionError("should not execute anything")

    result = await PlanExecuteStrategy(caller, executor).run(
        context=_context(), tools=())
    assert result.plan == ()
    assert result.final_content == "no tools needed"


# ---------- Reflexion ----------

async def test_reflexion_accepts_on_first_good_critique():
    async def caller(messages, tools):
        return ModelTurn(content="the answer", confidence=0.8)

    async def executor(name, args):
        raise AssertionError("no tools in this test")

    async def critic(messages, tools):
        return ModelTurn(content="GOOD, this is correct.")

    result = await ReflexionStrategy(caller, executor,
                                     critic_caller=critic).run(
        context=_context(), tools=())
    assert result.accepted is True
    assert result.attempts == 1
    assert result.final_content == "the answer"


async def test_reflexion_retries_until_critique_passes():
    attempts = {"n": 0}

    async def caller(messages, tools):
        attempts["n"] += 1
        return ModelTurn(content=f"answer v{attempts['n']}", confidence=0.5)

    async def executor(name, args):
        raise AssertionError("no tools in this test")

    critiques = iter(["Wrong, try again.", "Still off.", "GOOD now."])

    async def critic(messages, tools):
        return ModelTurn(content=next(critiques))

    result = await ReflexionStrategy(caller, executor, critic_caller=critic,
                                     max_reflections=3).run(
        context=_context(), tools=())
    assert result.accepted is True
    assert result.attempts == 3
    assert result.final_content == "answer v3"
    assert len(result.reflections) == 3


async def test_reflexion_gives_up_after_max_reflections():
    async def caller(messages, tools):
        return ModelTurn(content="never good enough", confidence=0.3)

    async def executor(name, args):
        raise AssertionError("no tools in this test")

    async def critic(messages, tools):
        return ModelTurn(content="Still wrong.")

    result = await ReflexionStrategy(caller, executor, critic_caller=critic,
                                     max_reflections=1).run(
        context=_context(), tools=())
    assert result.accepted is False
    assert result.attempts == 2  # 初次 + 1 次重试


# ---------- Debate ----------

async def test_debate_arbiter_picks_winner_by_index():
    candidates = iter(["answer A", "answer B", "answer C"])

    async def caller(messages, tools):
        return ModelTurn(content=next(candidates), confidence=0.5)

    async def executor(name, args):
        raise AssertionError("debate should never execute tools")

    async def arbiter(messages, tools):
        return ModelTurn(content="1")  # 选中 index 1 = "answer B"

    result = await DebateStrategy(caller, executor, arbiter_caller=arbiter,
                                  n_candidates=3).run(
        context=_context(), tools=())
    assert result.candidates == ("answer A", "answer B", "answer C")
    assert result.winner_index == 1
    assert result.final_content == "answer B"


async def test_debate_falls_back_to_highest_confidence_on_unparseable_arbiter():
    confidences = iter([0.2, 0.9, 0.4])

    async def caller(messages, tools):
        return ModelTurn(content="c", confidence=next(confidences))

    async def executor(name, args):
        raise AssertionError("debate should never execute tools")

    async def arbiter(messages, tools):
        return ModelTurn(content="not a number")

    result = await DebateStrategy(caller, executor, arbiter_caller=arbiter,
                                  n_candidates=3).run(
        context=_context(), tools=())
    assert result.winner_index == 1  # 置信度最高的候选


def test_debate_requires_at_least_two_candidates():
    async def caller(messages, tools):
        return ModelTurn(content="x")

    async def executor(name, args):
        return "ok"

    with pytest.raises(ValueError, match="at least 2"):
        DebateStrategy(caller, executor, n_candidates=1)
