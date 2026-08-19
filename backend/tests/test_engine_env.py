"""engine/env/simple.py：Environment SDK 的最小通用实现。"""
import pytest

from agent.engine.contracts import Environment, VirtualClock
from agent.engine.env.simple import SimpleEnvironment


def test_simple_environment_satisfies_the_protocol():
    env = SimpleEnvironment()
    assert isinstance(env, Environment)
    assert isinstance(env.clock(), VirtualClock)


def test_reset_clears_state_events_and_clock():
    env = SimpleEnvironment()
    env.perturb({"x": 1.0})
    env.inject({"type": "order.paid"})
    env.clock().advance(3600)
    env.reset(scenario="crisis", seed=42)
    assert env.observe() == {}
    assert env.events == []
    assert env.scenario == "crisis"
    assert env.seed == 42


def test_clock_advances_forward_only():
    env = SimpleEnvironment()
    t0 = env.clock().now()
    env.clock().advance(86400)
    t1 = env.clock().now()
    assert (t1 - t0).total_seconds() == 86400
    with pytest.raises(ValueError):
        env.clock().advance(-1)


def test_inject_appends_to_event_log_without_mutating_state():
    env = SimpleEnvironment()
    env.inject({"type": "price_changed", "delta_pct": 5})
    assert len(env.events) == 1
    assert env.events[0]["type"] == "price_changed"
    assert env.observe() == {}  # inject 不直写 state


def test_perturb_updates_observable_state():
    env = SimpleEnvironment()
    env.perturb({"commerce.gross_margin": 0.18})
    assert env.observe() == {"commerce.gross_margin": 0.18}


def test_replay_records_trace_id():
    env = SimpleEnvironment()
    env.replay("trace-123")
    assert env.replayed_from == "trace-123"
