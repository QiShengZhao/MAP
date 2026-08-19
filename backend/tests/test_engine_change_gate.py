"""engine/eval/change_gate.py：四类改动（prompt/model/playbook/tool）统一
过回归门禁的准入闸（docs/phase2/plan.md §2.3 交付第 3 条 + §6 出口指标）。
"""
import pytest

from agent.engine.contracts import (ContractError, EvalCase, EvalSuite, Expr,
                                  Score, Snapshot)
from agent.engine.eval import scoring
from agent.engine.eval.change_gate import (ALLOWED_LEVELS, ChangeDescriptor,
                                          ChangeGateReport, ChangeType,
                                          gate_change)
from agent.engine.eval.e2e import EpisodeResult, PerturbationCheck
from agent.engine.eval.runner import CaseResult, DecisionRecord, SuiteReport
from agent.engine.rsi.levels import SelfImproveLevel

pytestmark = pytest.mark.asyncio


def _snapshot() -> Snapshot:
    return Snapshot(signals={}, memory_hits=(), objective_id="obj1",
                    available_tools=("commerce.pricing.set",),
                    playbook_id="commerce.pricing.margin_recovery",
                    playbook_version=1, clock="2026-01-01T00:00:00Z")


def _case(case_id: str = "commerce.case1") -> EvalCase:
    return EvalCase(
        id=case_id, domain="commerce", input_snapshot=_snapshot(),
        assertions=(Expr.compile("price_cents >= cost_cents * 1.1"),),
        scoring="test.stub", n_repeats=1)


def _suite(*cases, gate_threshold=1.0, baseline_score=0.5,
          held_out_ratio=0.2) -> EvalSuite:
    cases = cases or (_case(),)
    return EvalSuite(id="commerce.suite", cases=cases,
                     baseline_score=baseline_score,
                     gate_threshold=gate_threshold,
                     held_out_ratio=held_out_ratio)


@pytest.fixture(autouse=True)
def _clean_registry():
    scoring.clear()
    scoring.register("test.stub",
                     lambda case, d: {"self_consistency": 1.0,
                                      "action_efficiency": 1.0})
    yield
    scoring.clear()


async def _good_decider(snap):
    return DecisionRecord(action="commerce.pricing.set",
                          variables={"price_cents": 1200, "cost_cents": 1000},
                          cost_tokens=10)


async def _bad_decider(snap):
    return DecisionRecord(action="commerce.pricing.set",
                          variables={"price_cents": 900, "cost_cents": 1000},
                          cost_tokens=10)


def _counting_decider(inner=_good_decider):
    calls = {"n": 0}

    async def _d(snap):
        calls["n"] += 1
        return await inner(snap)

    return _d, calls


# ---------------------------------------------------------------- happy path


async def test_prompt_change_lb_happy_path():
    descriptor = ChangeDescriptor(change_type=ChangeType.PROMPT,
                                  rsi_level=SelfImproveLevel.L_B,
                                  target="commerce.pricing.system_prompt",
                                  description="措辞调整")
    report = await gate_change(descriptor, _suite(), _good_decider)
    assert report.approved is True
    assert report.reason == "approved"
    assert isinstance(report.eval_report, SuiteReport)


async def test_model_change_la_happy_path():
    descriptor = ChangeDescriptor(change_type=ChangeType.MODEL,
                                  rsi_level=SelfImproveLevel.L_A,
                                  target="commerce.decider.model_v2")
    report = await gate_change(descriptor, _suite(), _good_decider)
    assert report.approved is True
    assert report.reason == "approved"


async def test_playbook_change_la_happy_path():
    descriptor = ChangeDescriptor(change_type=ChangeType.PLAYBOOK,
                                  rsi_level=SelfImproveLevel.L_A,
                                  target="commerce.pricing.margin_recovery")
    report = await gate_change(descriptor, _suite(), _good_decider)
    assert report.approved is True


async def test_playbook_change_lc_happy_path_with_human_approval():
    descriptor = ChangeDescriptor(change_type=ChangeType.PLAYBOOK,
                                  rsi_level=SelfImproveLevel.L_C,
                                  target="commerce.pricing.margin_recovery",
                                  description="新增步骤")
    report = await gate_change(descriptor, _suite(), _good_decider,
                               human_approved=True)
    assert report.approved is True
    assert report.reason == "approved"


async def test_tool_change_ld_happy_path_with_review_and_sandbox():
    descriptor = ChangeDescriptor(change_type=ChangeType.TOOL,
                                  rsi_level=SelfImproveLevel.L_D,
                                  target="commerce.pricing.bulk_reprice")
    report = await gate_change(descriptor, _suite(), _good_decider,
                               human_approved=True, sandbox_passed=True)
    assert report.approved is True
    assert report.reason == "approved"


# ---------------------------------------------------------------- 前置拒绝


async def test_lc_without_human_review_rejected_and_eval_not_run():
    decider, calls = _counting_decider()
    descriptor = ChangeDescriptor(change_type=ChangeType.PLAYBOOK,
                                  rsi_level=SelfImproveLevel.L_C,
                                  target="commerce.pricing.margin_recovery")
    report = await gate_change(descriptor, _suite(), decider,
                               human_approved=False)
    assert report.approved is False
    assert report.reason == "human_review_required"
    assert report.eval_report is None
    assert calls["n"] == 0  # eval 没跑，省成本


async def test_ld_without_sandbox_rejected_even_with_human_review():
    decider, calls = _counting_decider()
    descriptor = ChangeDescriptor(change_type=ChangeType.TOOL,
                                  rsi_level=SelfImproveLevel.L_D,
                                  target="commerce.pricing.bulk_reprice")
    report = await gate_change(descriptor, _suite(), decider,
                               human_approved=True, sandbox_passed=False)
    assert report.approved is False
    assert report.reason == "sandbox_tests_required"
    assert report.eval_report is None
    assert calls["n"] == 0

    # sandbox_passed 缺省（None）同样不算过
    report2 = await gate_change(descriptor, _suite(), decider,
                                human_approved=True)
    assert report2.approved is False
    assert report2.reason == "sandbox_tests_required"


# ---------------------------------------------------------------- eval 红拒


async def test_eval_gate_failed_rejected():
    descriptor = ChangeDescriptor(change_type=ChangeType.MODEL,
                                  rsi_level=SelfImproveLevel.L_A,
                                  target="commerce.decider.model_v2")
    report = await gate_change(descriptor, _suite(gate_threshold=1.0),
                               _bad_decider)
    assert report.approved is False
    assert report.reason == "eval_gate_failed"
    assert isinstance(report.eval_report, SuiteReport)
    assert report.eval_report.gate_passed is False


# ---------------------------------------------------------------- held-out


async def test_gate_change_forces_include_held_out(monkeypatch):
    calls = {}

    def _passing_result(held_out: bool) -> CaseResult:
        score = Score(compliance=True, approval_correct=True,
                     attribution_valid=True)
        return CaseResult(case_id="commerce.case1", held_out=held_out,
                          repeats=(), score=score, soft_score=1.0,
                          passed=True)

    async def _fake_run_suite(suite, decider, *, include_held_out=False,
                              held_out_salt="", registry=None, policy=None,
                              soft_score_fn=None):
        calls["include_held_out"] = include_held_out
        # 非空、全通过的结果集——只验证「forced include_held_out」这一件
        # 事，不依赖空集 gate_passed 的真空语义（TASK 3B6-0 之后空集显式
        # 判假，见 test_gate_change_forces_include_held_out_but_no_results
        # _fails_closed）。
        return SuiteReport(suite_id=suite.id,
                           results=(_passing_result(False),
                                    _passing_result(True)))

    import agent.engine.eval.change_gate as change_gate_mod
    monkeypatch.setattr(change_gate_mod, "run_suite", _fake_run_suite)

    descriptor = ChangeDescriptor(change_type=ChangeType.MODEL,
                                  rsi_level=SelfImproveLevel.L_A,
                                  target="commerce.decider.model_v2")
    report = await gate_change(descriptor, _suite(), _good_decider)
    assert calls["include_held_out"] is True
    assert report.approved is True


async def test_gate_change_fails_closed_on_empty_eval_results(monkeypatch):
    """TASK 3B6-0：suite 没有产出任何结果（空 results）必须显式拒绝，
    不能被 ``all(())`` 的真空语义悄悄放行成「过闸」。"""
    async def _fake_run_suite(suite, decider, *, include_held_out=False,
                              held_out_salt="", registry=None, policy=None,
                              soft_score_fn=None):
        return SuiteReport(suite_id=suite.id, results=())

    import agent.engine.eval.change_gate as change_gate_mod
    monkeypatch.setattr(change_gate_mod, "run_suite", _fake_run_suite)

    descriptor = ChangeDescriptor(change_type=ChangeType.MODEL,
                                  rsi_level=SelfImproveLevel.L_A,
                                  target="commerce.decider.model_v2")
    report = await gate_change(descriptor, _suite(), _good_decider)
    assert report.approved is False
    assert report.reason == "eval_gate_failed"
    assert report.eval_report.gate_passed is False
    assert report.eval_report.pass_rate is None


# ---------------------------------------------------------------- ±50% 扰动门
#
# docs/phase2/plan.md §3.4 硬规则 2：sim→prod 前必须过 ±50% 扰动。
# ``e2e.run_perturbation_gate`` 此前是座孤岛（全仓唯一引用它的地方是它
# 自己的测试）；下面几条验证它已经真的接进 ``gate_change``——「不跑扰动
# 门就过不了闸」精确的含义是：一旦调用方传了 ``perturbation``，
# ``approved=True`` 就不可能绕开 ``run_perturbation_gate`` 产生。


def _perturbation_check() -> PerturbationCheck:
    async def _episode(environment):
        return EpisodeResult()

    return PerturbationCheck(
        case=_case("commerce.perturbation.case"),
        environment_factory=lambda: object(),
        episode=_episode, perturb_params={"factor": 1.0}, seed=1)


async def test_gate_change_skips_perturbation_when_not_provided(monkeypatch):
    """防退化：不传 ``perturbation`` 时必须退回只看 B 层的旧行为——
    ``run_perturbation_gate`` 一次都不该被调用。这是本次接线不能悄悄把
    扰动门变成所有改动都强制要跑的全局前置条件（多数改动类型目前还没有
    仿真 Environment 可用）。"""
    calls = {"n": 0}

    async def _fake_run_perturbation_gate(*args, **kwargs):
        calls["n"] += 1
        raise AssertionError(
            "run_perturbation_gate 不该在未提供 perturbation 时被调用")

    import agent.engine.eval.change_gate as change_gate_mod
    monkeypatch.setattr(change_gate_mod, "run_perturbation_gate",
                        _fake_run_perturbation_gate)

    descriptor = ChangeDescriptor(change_type=ChangeType.MODEL,
                                  rsi_level=SelfImproveLevel.L_A,
                                  target="commerce.decider.model_v2")
    report = await gate_change(descriptor, _suite(), _good_decider)
    assert report.approved is True
    assert calls["n"] == 0


async def test_gate_change_requires_perturbation_to_pass(monkeypatch):
    """提供了 perturbation——即便 B 层 suite 全绿，扰动门没跑赢也一律
    拒绝：B 层通过之后 approval 还要再过这一关，没有半路放行的分支。"""
    calls = {}

    class _FakePerturbationReport:
        passed = False

    async def _fake_run_perturbation_gate(case, environment_factory, episode,
                                          *, perturb_params, seed, factors,
                                          suite=None):
        calls["args"] = (case.id, perturb_params, seed, factors,
                         suite is not None)
        return _FakePerturbationReport()

    import agent.engine.eval.change_gate as change_gate_mod
    monkeypatch.setattr(change_gate_mod, "run_perturbation_gate",
                        _fake_run_perturbation_gate)

    descriptor = ChangeDescriptor(change_type=ChangeType.MODEL,
                                  rsi_level=SelfImproveLevel.L_A,
                                  target="commerce.decider.model_v2")
    check = _perturbation_check()
    report = await gate_change(descriptor, _suite(), _good_decider,
                               perturbation=check)
    assert report.approved is False
    assert report.reason == "perturbation_gate_failed"
    # eval_report 仍然是 B 层那份（已经跑过、已经绿），不是 None——扰动门
    # 是 B 层之后的额外一关，不是取代 B 层的前置拒绝。
    assert report.eval_report is not None
    assert report.eval_report.gate_passed is True
    assert calls["args"] == (check.case.id, check.perturb_params, check.seed,
                             check.factors, True)


async def test_gate_change_approves_when_perturbation_passes(monkeypatch):
    class _FakePerturbationReport:
        passed = True

    async def _fake_run_perturbation_gate(*args, **kwargs):
        return _FakePerturbationReport()

    import agent.engine.eval.change_gate as change_gate_mod
    monkeypatch.setattr(change_gate_mod, "run_perturbation_gate",
                        _fake_run_perturbation_gate)

    descriptor = ChangeDescriptor(change_type=ChangeType.MODEL,
                                  rsi_level=SelfImproveLevel.L_A,
                                  target="commerce.decider.model_v2")
    report = await gate_change(descriptor, _suite(), _good_decider,
                               perturbation=_perturbation_check())
    assert report.approved is True
    assert report.reason == "approved"


async def test_gate_change_perturbation_not_run_when_b_layer_already_red(
        monkeypatch):
    """B 层没过就不该再跑扰动门（省成本，与 held-out/沙箱前置项同精神：
    早失败早停，不做多余的仿真开销）。"""
    calls = {"n": 0}

    async def _fake_run_perturbation_gate(*args, **kwargs):
        calls["n"] += 1
        raise AssertionError("B 层未过时不该再跑扰动门")

    import agent.engine.eval.change_gate as change_gate_mod
    monkeypatch.setattr(change_gate_mod, "run_perturbation_gate",
                        _fake_run_perturbation_gate)

    descriptor = ChangeDescriptor(change_type=ChangeType.MODEL,
                                  rsi_level=SelfImproveLevel.L_A,
                                  target="commerce.decider.model_v2")
    report = await gate_change(descriptor, _suite(gate_threshold=1.0),
                               _bad_decider, perturbation=_perturbation_check())
    assert report.approved is False
    assert report.reason == "eval_gate_failed"
    assert calls["n"] == 0


# ---------------------------------------------------------------- 构造期校验


def test_illegal_change_type_raises_contract_error():
    with pytest.raises(ContractError):
        ChangeDescriptor(change_type="not-a-real-type",
                         rsi_level=SelfImproveLevel.L_A, target="x")


def test_illegal_rsi_level_raises_contract_error():
    with pytest.raises(ContractError):
        ChangeDescriptor(change_type=ChangeType.PROMPT,
                         rsi_level="L-Z", target="x")


def test_rsi_level_not_allowed_for_change_type_raises():
    # PROMPT 只允许 L-B，给它 L-A 应该在构造期就被拒
    with pytest.raises(ContractError):
        ChangeDescriptor(change_type=ChangeType.PROMPT,
                         rsi_level=SelfImproveLevel.L_A, target="x")
    # TOOL 只允许 L-D
    with pytest.raises(ContractError):
        ChangeDescriptor(change_type=ChangeType.TOOL,
                         rsi_level=SelfImproveLevel.L_A, target="x")


def test_empty_target_raises_contract_error():
    with pytest.raises(ContractError):
        ChangeDescriptor(change_type=ChangeType.PROMPT,
                         rsi_level=SelfImproveLevel.L_B, target="")


# ---------------------------------------------------------------- 映射表完整性


def test_allowed_levels_covers_every_change_type():
    assert set(ChangeType) == set(ALLOWED_LEVELS)
    for change_type, levels in ALLOWED_LEVELS.items():
        assert levels, f"{change_type} has no allowed rsi_level"
        for level in levels:
            assert isinstance(level, SelfImproveLevel)


def test_allowed_levels_matches_spec_mapping():
    assert ALLOWED_LEVELS[ChangeType.PROMPT] == frozenset({SelfImproveLevel.L_B})
    assert ALLOWED_LEVELS[ChangeType.MODEL] == frozenset({SelfImproveLevel.L_A})
    assert ALLOWED_LEVELS[ChangeType.PLAYBOOK] == frozenset(
        {SelfImproveLevel.L_A, SelfImproveLevel.L_C})
    assert ALLOWED_LEVELS[ChangeType.TOOL] == frozenset({SelfImproveLevel.L_D})
