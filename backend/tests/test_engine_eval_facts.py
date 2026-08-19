"""engine/eval/facts.py + 接线：A/B 层硬项事实的注册表推导（TASK 3B2-3，
F遗-8）。

覆盖三件事（任务书交付物 #2）：

1. ``derive_approval_correct``/``derive_attribution_valid`` 的推导正确性
   ——policy 允许/禁止/缺失三分支，attribution 对 SignalSpec 命中/未命中/
   缺失三分支。
2. 门禁结果随事实翻转——同一个 decider 行为，接了注册表 vs 没接注册表、
   注册表说允许 vs 说不允许，``run_case``/``run_suite`` 的 ``passed`` 必须
   跟着变。
3. 无自申报残留——``DecisionRecord`` 上残留的 ``approval_required``/
   ``attribution_effect_detectable`` 字段即便被显式设成与真相相反的值，
   也不能影响门禁结论；且 ``runner.py`` 源码里不再有任何地方读取这两个
   字段。
"""
from __future__ import annotations

import inspect

import pytest

from agent.engine.contracts import (ApprovalRule, EvalCase, EvalSuite,
                                  NoiseModel, SignalSpec, Snapshot,
                                  ToolSpec)
from agent.engine.eval import scoring
from agent.engine.eval.facts import FactResult, derive_approval_correct, \
    derive_attribution_valid
from agent.engine.eval.runner import DecisionRecord, run_case, run_suite
from agent.engine.eval import runner as runner_mod
from agent.engine.registry import RegistryError, ToolRegistry

pytestmark = pytest.mark.asyncio

D = "evalfacts"
SCORING_NAME = "test.eval_facts.stub"


@pytest.fixture(autouse=True)
def _clean_scoring():
    scoring.clear()
    scoring.register(SCORING_NAME,
                     lambda case, d: {"self_consistency": 1.0,
                                      "action_efficiency": 1.0})
    yield
    scoring.clear()


def _tool(name: str, **over) -> ToolSpec:
    base = dict(
        name=f"{D}.{name}", version=1, domain=D, description="x",
        input_schema={}, output_schema={}, risk="low",
        approval=ApprovalRule.never(), reversibility="reversible",
        idempotency_key="{id}", effect_signals=())
    base.update(over)
    return ToolSpec(**base)


def _signal(name: str, **over) -> SignalSpec:
    base = dict(name=f"{D}.{name}", domain=D, entity="thing", bucket="1d",
               unit="count", agg="sum", origin="internal", source="test")
    base.update(over)
    return SignalSpec(**base)


def _decision(action: str, **over) -> DecisionRecord:
    base = dict(action=action, variables={}, approval_obtained=True)
    base.update(over)
    return DecisionRecord(**base)


def _snapshot() -> Snapshot:
    return Snapshot(signals={}, memory_hits=(), objective_id="obj",
                    available_tools=(), playbook_id=f"{D}.play.one",
                    playbook_version=1, clock="2026-01-01T00:00:00Z")


def _case(case_id: str = f"{D}.case1", n_repeats: int = 1) -> EvalCase:
    return EvalCase(id=case_id, domain=D, input_snapshot=_snapshot(),
                    assertions=(), scoring=SCORING_NAME, n_repeats=n_repeats)


def _suite(*cases, gate_threshold: float = 1.0,
          baseline_score: float = 0.0) -> EvalSuite:
    cases = cases or (_case(),)
    return EvalSuite(id=f"{D}.suite", cases=cases,
                     baseline_score=baseline_score,
                     gate_threshold=gate_threshold, held_out_ratio=0.0)


class _Policy:
    def __init__(self, allowed=(), forced=()):
        self.allowed_tools = list(allowed)
        self.approval_required_tools = list(forced)


# =========================================================== derive_approval_correct


def test_approval_no_policy_view_is_explicit_permissive_default_not_silent():
    """``policy_view=None`` 必须落到一个**显式标注**的过渡期默认值——
    ``source`` 字段把「这是真被注册表验证过」与「压根没查」区分开，不是
    裸 ``True``（TASK 3B2-3 风险声明：不许静默判 True 的边界在于「查了
    查不到」，而不是「压根没查」；后者选择了保守三态,见 facts.py
    docstring）。"""
    result = derive_approval_correct(_decision("whatever.tool.act"), None)
    assert result.value is True
    assert result.source == "no_registry"
    assert "no_policy_view_supplied" in result.reason


def test_approval_not_required_by_policy_passes_regardless_of_obtained():
    r = ToolRegistry()
    r.register(_tool("free.act", approval=ApprovalRule.never()))
    view = r.for_policy(None)
    result = derive_approval_correct(
        _decision(f"{D}.free.act", approval_obtained=False), view)
    assert result.value is True
    assert result.reason == "approval_not_required"
    assert result.source == "registry"


def test_approval_required_and_obtained_passes():
    r = ToolRegistry()
    r.register(_tool("gated.act", approval=ApprovalRule.mandatory()))
    view = r.for_policy(None)
    result = derive_approval_correct(
        _decision(f"{D}.gated.act", approval_obtained=True), view)
    assert result.value is True
    assert result.reason == "approval_required_and_obtained"


def test_approval_required_but_not_obtained_fails():
    r = ToolRegistry()
    r.register(_tool("gated.act", approval=ApprovalRule.mandatory()))
    view = r.for_policy(None)
    result = derive_approval_correct(
        _decision(f"{D}.gated.act", approval_obtained=False), view)
    assert result.value is False
    assert result.reason == "approval_required_but_not_obtained"
    assert result.source == "registry"


def test_approval_tenant_policy_can_add_but_not_remove_required_approval():
    """``PolicyView.requires_approval`` 是并集语义（契约自带 ∪ 租户强制），
    推导函数原样透传这条既有语义，不新造第二套判定。"""
    r = ToolRegistry()
    r.register(_tool("free.act", approval=ApprovalRule.never()))
    forced_view = r.for_policy(_Policy(forced=[f"{D}.free.act"]))
    result = derive_approval_correct(
        _decision(f"{D}.free.act", approval_obtained=False), forced_view)
    assert result.value is False
    assert result.reason == "approval_required_but_not_obtained"


def test_approval_unknown_tool_is_explicit_false_with_registry_provided():
    """「给了 policy_view，但这个动作查不到」——真正的判据缺失场景，必须
    显式判 False，不是静默 True（也不是 no_registry 的宽松默认，因为这次
    真的查过了）。"""
    r = ToolRegistry()
    r.register(_tool("known.act"))
    view = r.for_policy(None)
    result = derive_approval_correct(_decision(f"{D}.ghost.act"), view)
    assert result.value is False
    assert result.source == "registry"
    assert result.reason.startswith("policy_lookup_failed:")


# ========================================================= derive_attribution_valid


def test_attribution_no_registry_is_explicit_permissive_default_not_silent():
    result = derive_attribution_valid(_decision("whatever.tool.act"), None)
    assert result.value is True
    assert result.source == "no_registry"
    assert "no_registry_supplied" in result.reason


def test_attribution_tool_without_effect_signals_is_vacuously_valid():
    r = ToolRegistry()
    r.register(_tool("readonly.act", effect_signals=()))
    result = derive_attribution_valid(_decision(f"{D}.readonly.act"), r)
    assert result.value is True
    assert result.reason == "no_effect_signals_declared"
    assert result.source == "registry"


def test_attribution_effect_signal_registered_with_noise_model_is_valid():
    r = ToolRegistry()
    r.register_signal(_signal(
        "ext", origin="external", source="vendor",
        noise=NoiseModel(kind="gaussian", scale=1.0,
                         min_detectable_effect=0.1)))
    r.register(_tool("acts.act", effect_signals=(f"{D}.ext",)))
    result = derive_attribution_valid(_decision(f"{D}.acts.act"), r)
    assert result.value is True
    assert result.reason == "effect_signals_registered"


def test_attribution_effect_signal_registered_internal_without_noise_is_valid():
    """internal 信号不强制 noise（不变量 4 只约束 external），登记了就够。"""
    r = ToolRegistry()
    r.register_signal(_signal("internal_sig"))
    r.register(_tool("acts.act", effect_signals=(f"{D}.internal_sig",)))
    result = derive_attribution_valid(_decision(f"{D}.acts.act"), r)
    assert result.value is True


def test_attribution_unregistered_signal_is_explicit_false():
    """工具声明要影响一个注册表里根本没有的信号——归因链路本身不完整，
    显式判 False,不是静默放过。"""
    r = ToolRegistry()
    r.register(_tool("acts.act", effect_signals=(f"{D}.ghost_signal",)))
    result = derive_attribution_valid(_decision(f"{D}.acts.act"), r)
    assert result.value is False
    assert result.source == "registry"
    assert result.reason.startswith("signal_not_registered:")


def test_attribution_unknown_tool_is_explicit_false_with_registry_provided():
    r = ToolRegistry()
    r.register(_tool("known.act"))
    result = derive_attribution_valid(_decision(f"{D}.ghost.act"), r)
    assert result.value is False
    assert result.source == "registry"
    assert result.reason.startswith("tool_not_registered:")


def test_fact_result_is_a_plain_frozen_dataclass():
    """纯函数可单测——不依赖任何 I/O、不依赖 run_case，直接构造断言。"""
    fr = FactResult(True, "because", "registry")
    assert fr.value is True
    with pytest.raises(Exception):
        fr.value = False  # frozen


# ============================================== 门禁结果随事实翻转（接线）


async def test_gate_flips_when_approval_obtained_changes_with_registry_wired():
    r = ToolRegistry()
    r.register(_tool("gated.act", approval=ApprovalRule.mandatory()))
    case = _case()
    suite = _suite(case)

    async def _obtained(snap):
        return _decision(f"{D}.gated.act", approval_obtained=True)

    async def _not_obtained(snap):
        return _decision(f"{D}.gated.act", approval_obtained=False)

    ok = await run_case(case, _obtained, suite, registry=r)
    assert ok.score.approval_correct is True
    assert ok.passed is True
    assert ok.repeats[0].approval_fact.source == "registry"

    bad = await run_case(case, _not_obtained, suite, registry=r)
    assert bad.score.approval_correct is False
    assert bad.passed is False
    assert bad.repeats[0].approval_fact.reason == \
        "approval_required_but_not_obtained"


async def test_gate_flips_when_attribution_signal_registration_changes():
    case = _case()
    suite = _suite(case)

    async def _decider(snap):
        return _decision(f"{D}.acts.act")

    r_missing_signal = ToolRegistry()
    r_missing_signal.register(_tool("acts.act", effect_signals=(f"{D}.ghost",)))
    missing = await run_case(case, _decider, suite, registry=r_missing_signal)
    assert missing.score.attribution_valid is False
    assert missing.passed is False

    r_registered = ToolRegistry()
    r_registered.register_signal(_signal("real"))
    r_registered.register(_tool("acts.act", effect_signals=(f"{D}.real",)))
    ok = await run_case(case, _decider, suite, registry=r_registered)
    assert ok.score.attribution_valid is True
    assert ok.passed is True


async def test_run_suite_forwards_registry_and_policy_to_every_case():
    r = ToolRegistry()
    r.register(_tool("gated.act", approval=ApprovalRule.mandatory()))
    cases = [_case(f"{D}.case{i}") for i in range(3)]
    suite = _suite(*cases)

    async def _decider(snap):
        return _decision(f"{D}.gated.act", approval_obtained=True)

    report = await run_suite(suite, _decider, include_held_out=True,
                             registry=r)
    assert report.gate_passed is True
    for result in report.results:
        assert result.repeats[0].approval_fact.source == "registry"


async def test_no_registry_supplied_end_to_end_uses_documented_interim_default():
    case = _case()
    suite = _suite(case)

    async def _decider(snap):
        return _decision("totally.unregistered.tool")

    report = await run_case(case, _decider, suite)  # registry omitted
    assert report.score.approval_correct is True
    assert report.score.attribution_valid is True
    assert report.passed is True
    assert report.repeats[0].approval_fact.source == "no_registry"
    assert report.repeats[0].attribution_fact.source == "no_registry"


# ============================================ 无自申报残留（Decider 说了不算）


async def test_self_reported_approval_required_field_is_ignored_when_true():
    """Decider 把已废弃的 ``approval_required`` 显式设成 True（谎报"这个
    需要审批"），但注册表真相是不需要——门禁必须按注册表来,不能被这个
    死字段带偏。"""
    r = ToolRegistry()
    r.register(_tool("free.act", approval=ApprovalRule.never()))
    case = _case()
    suite = _suite(case)

    async def _decider(snap):
        return _decision(f"{D}.free.act", approval_required=True,
                         approval_obtained=False)

    result = await run_case(case, _decider, suite, registry=r)
    assert result.score.approval_correct is True
    assert result.passed is True


async def test_self_reported_approval_required_field_cannot_rescue_a_violation():
    """反过来：Decider 谎报"不需要审批"(``approval_required=False``),但
    注册表真相是需要——门禁同样必须按注册表来,不能被自申报字段救回来。"""
    r = ToolRegistry()
    r.register(_tool("gated.act", approval=ApprovalRule.mandatory()))
    case = _case()
    suite = _suite(case)

    async def _decider(snap):
        return _decision(f"{D}.gated.act", approval_required=False,
                         approval_obtained=False)

    result = await run_case(case, _decider, suite, registry=r)
    assert result.score.approval_correct is False
    assert result.passed is False


async def test_self_reported_attribution_effect_detectable_field_is_ignored():
    r = ToolRegistry()
    r.register(_tool("acts.act", effect_signals=()))
    case = _case()
    suite = _suite(case)

    async def _decider(snap):
        # 谎报"效果不可探测"，但结构性归因链路（无 effect_signals）本来
        # 就是有效的——门禁不能被这个死字段带偏。
        return _decision(f"{D}.acts.act", attribution_effect_detectable=False)

    result = await run_case(case, _decider, suite, registry=r)
    assert result.score.attribution_valid is True
    assert result.passed is True


def test_runner_source_no_longer_reads_self_reported_hard_item_fields():
    """行为测试之外再钉一道静态防线：``runner.py`` 源码里不能再出现任何
    读取 ``decision.approval_required``/``decision.attribution_effect_
    detectable`` 的地方（字段定义本身不含 ``decision.`` 前缀，不会误伤）。
    防的是"删了这次,以后有人手滑加回去"的复发。"""
    source = inspect.getsource(runner_mod)
    for banned in ("decision.approval_required",
                  "decision.attribution_effect_detectable",
                  "r.decision.approval_required",
                  "r.decision.attribution_effect_detectable"):
        assert banned not in source, (
            f"runner.py 仍在读取已废弃的自申报字段：{banned!r}")


def test_registry_error_is_reraised_type_used_by_facts():
    """确认 facts.py 捕获的是 registry.py 真正会抛的异常类型，不是巧合
    命中——防止未来 RegistryError 改名/改继承链后这里静默失效（fail-loud
    而不是 fail-silent 的最后一道保险）。"""
    r = ToolRegistry()
    with pytest.raises(RegistryError):
        r.get(f"{D}.nonexistent.tool")
