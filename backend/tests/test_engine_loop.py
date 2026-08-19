"""engine/loop/：三重终止条件 + LoopStrategy 接口契约。"""
from agent.engine.loop.strategy import LoopParadigm, LoopStrategy
from agent.engine.loop.termination import (TerminationPolicy, TerminationState,
                                         evaluate)

POLICY = TerminationPolicy(max_turns=10, confidence_threshold=0.85,
                           max_cost_usd=2.0, marginal_gain_window=3,
                           marginal_gain_floor=0.02)


def test_continues_when_nothing_triggered():
    state = TerminationState(turn=1, confidence=0.3, cost_usd_spent=0.1,
                             marginal_gain_history=(0.2, 0.15))
    decision = evaluate(state, POLICY)
    assert decision.should_stop is False


def test_stops_on_max_turns():
    state = TerminationState(turn=10, confidence=0.1, cost_usd_spent=0.0)
    decision = evaluate(state, POLICY)
    assert decision.should_stop is True
    assert decision.reason == "max_turns"


def test_stops_on_confidence_reached():
    state = TerminationState(turn=3, confidence=0.9, cost_usd_spent=0.5)
    decision = evaluate(state, POLICY)
    assert decision.should_stop is True
    assert decision.reason == "confidence_reached"


def test_stops_on_cost_exceeded():
    state = TerminationState(turn=3, confidence=0.2, cost_usd_spent=2.5)
    decision = evaluate(state, POLICY)
    assert decision.should_stop is True
    assert decision.reason == "cost_exceeded"


def test_stops_on_marginal_gain_decay():
    # 连续 3 轮置信度增量都低于 floor（0.02）
    state = TerminationState(turn=5, confidence=0.4, cost_usd_spent=0.3,
                             marginal_gain_history=(0.3, 0.01, 0.015, 0.005))
    decision = evaluate(state, POLICY)
    assert decision.should_stop is True
    assert decision.reason == "marginal_gain_decay"


def test_marginal_gain_needs_full_window_of_low_values():
    # 只有 2 轮低增量，窗口要求 3 轮，不该触发
    state = TerminationState(turn=5, confidence=0.4, cost_usd_spent=0.3,
                             marginal_gain_history=(0.3, 0.01, 0.015))
    decision = evaluate(
        state, TerminationPolicy(max_turns=10, marginal_gain_window=3))
    assert decision.should_stop is False


def test_loop_paradigm_enum_has_four_members_matching_doc():
    assert {p.value for p in LoopParadigm} == {
        "react", "plan_execute", "reflexion", "debate"}


def test_loop_strategy_protocol_accepts_conforming_implementation():
    class _Impl:
        paradigm = LoopParadigm.REACT

        async def run(self, *, context, tools, budget):
            return "ok"

    impl = _Impl()
    assert isinstance(impl, LoopStrategy)
