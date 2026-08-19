"""``engine/eval/triggers.py``：在线 eval 触发器契约（TASK 3B6-3）。

纯契约测试——不存在"执行"可测（执行在 3G），只测 ``TriggerSpec`` 的
构造期校验与 ``matches()`` 纯判定逻辑本身。
"""
import pytest

from agent.engine.contracts import ContractError, Expr
from agent.engine.eval.triggers import TriggerSpec

pytestmark = pytest.mark.asyncio


def test_trigger_spec_of_builds_unconditional_trigger():
    spec = TriggerSpec.of("t1", "decision.settled", "suite.a")
    assert spec.condition is None
    assert spec.matches("decision.settled", {}) is True


def test_trigger_spec_of_compiles_condition():
    spec = TriggerSpec.of("t2", "decision.settled", "suite.a",
                          condition="verdict == 'miss'")
    assert isinstance(spec.condition, Expr)
    assert spec.matches("decision.settled", {"verdict": "miss"}) is True
    assert spec.matches("decision.settled", {"verdict": "hit"}) is False


def test_trigger_spec_matches_requires_exact_event_name():
    spec = TriggerSpec.of("t3", "decision.settled", "suite.a")
    assert spec.matches("decision.settled.v2", {}) is False
    assert spec.matches("other.event", {}) is False


def test_trigger_spec_rejects_empty_name():
    with pytest.raises(ContractError):
        TriggerSpec(name="", event="e", suite_key="s")


def test_trigger_spec_rejects_empty_event():
    with pytest.raises(ContractError):
        TriggerSpec(name="t", event="", suite_key="s")


def test_trigger_spec_rejects_empty_suite_key():
    with pytest.raises(ContractError):
        TriggerSpec(name="t", event="e", suite_key="")


def test_trigger_spec_is_frozen():
    spec = TriggerSpec.of("t4", "decision.settled", "suite.a")
    with pytest.raises(Exception):
        spec.name = "changed"  # type: ignore[misc]


def test_trigger_spec_of_treats_empty_condition_string_as_unconditional():
    spec = TriggerSpec.of("t5", "decision.settled", "suite.a", condition="")
    assert spec.condition is None
