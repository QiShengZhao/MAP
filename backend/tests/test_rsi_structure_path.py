"""engine/rsi/structure_path.py：L-C 结构级窄通路（docs/phase2/plan.md
§2.4「剧本图（增删步骤）、工具组合、编排拓扑」= 四层级窄通路的最后
一条，L-A 已在 apply.py、L-B 在 text_path.py、L-D 在 code_path.py）。

与 ``test_rsi_code_path.py``/``test_engine_rsi_text_path.py`` 同构造
方式：域无关的假工具/假剧本/假 decider，只验证编排本身的门禁次序、
「结构是否相同」的判据、以及失败通道，不涉及任何真实业务语义。
"""
import ast
from datetime import datetime
from pathlib import Path

import pytest

from agent.engine.contracts import (ApprovalRule, CandidateAction, ContractError,
                                  EvalCase, EvalSuite, ExpectedEffect, Expr,
                                  Playbook, Snapshot, ToolSpec, Trigger)
from agent.engine.eval import scoring as scoring_registry
from agent.engine.eval.change_gate import ChangeGateReport
from agent.engine.eval.runner import DecisionRecord
from agent.engine.registry import ToolRegistry
from agent.engine.rsi.guard import (ProtectedResource, RSIChangeKind,
                                  RSIPermissionError, RSIProposal)
from agent.engine.rsi.levels import SelfImproveLevel
from agent.engine.rsi.pacing import DeploymentRecord, PacingContext, PacingPolicy
from agent.engine.rsi.structure_path import (PlaybookStructureChange,
                                           StructureApplyResult, StructureDiff,
                                           apply_structure_change)


def _pacing() -> PacingContext:
    return PacingContext(policy=PacingPolicy(weekly_cap=10),
                         now=datetime(2026, 1, 1), env="sim")


def _action(tool: str = "alpha.thing.adjust", param_space=None) -> CandidateAction:
    return CandidateAction(tool=tool, version=1,
                           param_space=param_space or {})


def _playbook(version: int = 1, actions=None,
             min_delta: float = 1.0) -> Playbook:
    return Playbook(
        id="alpha.play.one", version=version, domain="alpha",
        trigger=Trigger.of("alpha.metric.rate", "rate >= 0.3"),
        activation_lag="0s", observation_window="7d", attribution="holdout",
        candidate_actions=actions or (_action(),),
        expected_effect=ExpectedEffect(signal="alpha.metric.gain",
                                       direction="up", min_delta=min_delta))


def _suite(passing: bool = True) -> EvalSuite:
    scoring_registry.register(
        "alpha.structure.scoring", lambda case, d: {"self_consistency": 1.0,
                                                     "action_efficiency": 1.0})
    assertion = "value <= 1" if passing else "value >= 999"
    case = EvalCase(
        id="alpha.structure.case.one", domain="alpha",
        input_snapshot=Snapshot(signals={}, memory_hits=(),
                                objective_id="alpha.obj",
                                available_tools=("alpha.thing.adjust",
                                                 "alpha.thing.notify"),
                                playbook_id="alpha.play.one",
                                playbook_version=1, clock="2026-01-01"),
        assertions=(Expr.compile(assertion),),
        scoring="alpha.structure.scoring", n_repeats=1)
    return EvalSuite(id="alpha.structure.suite", cases=(case,),
                     baseline_score=0.5, held_out_ratio=0.0)


def _proposal(resource=None, kind=RSIChangeKind.NEUTRAL) -> RSIProposal:
    return RSIProposal(level=SelfImproveLevel.L_C.value, resource=resource,
                       change_kind=kind, description="reshape playbook steps")


def _counting_decider(value: int = 0):
    calls = {"n": 0}

    async def _d(snapshot):
        calls["n"] += 1
        return DecisionRecord(action="alpha.thing.adjust",
                              variables={"value": value})

    return _d, calls


def _added_step_change(version: int = 2) -> PlaybookStructureChange:
    old = _playbook(version=1, actions=(_action("alpha.thing.adjust"),))
    new = _playbook(version=version,
                    actions=(_action("alpha.thing.adjust"),
                            _action("alpha.thing.notify")))
    return PlaybookStructureChange(old_playbook=old, new_playbook=new)


# ---------------------------------------------------------------- 「结构相同」判据


def test_pure_parameter_diff_is_rejected_at_construction():
    """两版剧本步骤拓扑签名相同（同一个工具、同一个顺序），只有
    expected_effect.min_delta 这个参数值不同——这是 L-A 该管的事，构造期
    直接拒绝并提示改走 apply.py。"""
    old = _playbook(version=1, min_delta=1.0,
                    actions=(_action("alpha.thing.adjust"),))
    new = _playbook(version=2, min_delta=5.0,
                    actions=(_action("alpha.thing.adjust"),))
    with pytest.raises(ContractError, match="parameter-only"):
        PlaybookStructureChange(old_playbook=old, new_playbook=new)


def test_param_space_only_diff_is_rejected_at_construction():
    """同一个工具序列，只有 param_space 里的数值不同——同上，param_space
    是参数级信息，不计入结构签名。"""
    old = _playbook(version=1,
                    actions=(_action("alpha.thing.adjust",
                                     param_space={"limit": 10}),))
    new = _playbook(version=2,
                    actions=(_action("alpha.thing.adjust",
                                     param_space={"limit": 99}),))
    with pytest.raises(ContractError, match="parameter-only"):
        PlaybookStructureChange(old_playbook=old, new_playbook=new)


def test_added_step_is_a_structural_change():
    change = _added_step_change()
    assert change.diff.added_steps == ("alpha.thing.notify",)
    assert change.diff.removed_steps == ()
    assert change.diff.reordered is False
    assert change.diff.is_structural is True


def test_removed_step_is_a_structural_change():
    old = _playbook(version=1,
                    actions=(_action("alpha.thing.adjust"),
                            _action("alpha.thing.notify")))
    new = _playbook(version=2, actions=(_action("alpha.thing.adjust"),))
    change = PlaybookStructureChange(old_playbook=old, new_playbook=new)
    assert change.diff.added_steps == ()
    assert change.diff.removed_steps == ("alpha.thing.notify",)
    assert change.diff.is_structural is True


def test_reordered_same_step_set_is_a_structural_change():
    """步骤集合完全一样，只是顺序变了——加/删都是空，但拓扑仍然变了，
    必须被判定为结构改动，不能被「集合相同」这种更粗的判法漏掉。"""
    old = _playbook(version=1,
                    actions=(_action("alpha.thing.adjust"),
                            _action("alpha.thing.notify")))
    new = _playbook(version=2,
                    actions=(_action("alpha.thing.notify"),
                            _action("alpha.thing.adjust")))
    change = PlaybookStructureChange(old_playbook=old, new_playbook=new)
    assert change.diff.added_steps == ()
    assert change.diff.removed_steps == ()
    assert change.diff.reordered is True
    assert change.diff.is_structural is True


def test_structure_diff_summary_contains_added_and_removed_steps():
    old = _playbook(version=1,
                    actions=(_action("alpha.thing.adjust"),
                            _action("alpha.thing.notify")))
    new = _playbook(version=2,
                    actions=(_action("alpha.thing.adjust"),
                            _action("alpha.thing.reprice")))
    change = PlaybookStructureChange(old_playbook=old, new_playbook=new)
    summary = change.diff.summary()
    assert "alpha.thing.reprice" in summary
    assert "alpha.thing.notify" in summary


def test_no_op_diff_summary_says_no_structural_change():
    diff = StructureDiff(added_steps=(), removed_steps=(), reordered=False)
    assert diff.is_structural is False
    assert "无结构改动" in diff.summary()


# ---------------------------------------------------------------- 谱系连续性


def test_version_must_bump_by_exactly_one():
    old = _playbook(version=1, actions=(_action("alpha.thing.adjust"),))
    new = _playbook(version=3,
                    actions=(_action("alpha.thing.adjust"),
                            _action("alpha.thing.notify")))
    with pytest.raises(ContractError, match="lineage"):
        PlaybookStructureChange(old_playbook=old, new_playbook=new)


def test_playbook_id_must_stay_the_same():
    old = _playbook(version=1, actions=(_action("alpha.thing.adjust"),))
    new = Playbook(
        id="alpha.play.other", version=2, domain="alpha",
        trigger=old.trigger, activation_lag="0s", observation_window="7d",
        attribution="holdout",
        candidate_actions=(_action("alpha.thing.adjust"),
                          _action("alpha.thing.notify")),
        expected_effect=old.expected_effect)
    with pytest.raises(ContractError, match="different playbook"):
        PlaybookStructureChange(old_playbook=old, new_playbook=new)


def test_valid_structural_change_constructs():
    change = _added_step_change()
    assert change.new_playbook.version == 2
    assert change.old_playbook.id == change.new_playbook.id


# ---------------------------------------------------------------- happy path


async def test_happy_path_applies_with_old_playbook_rollback():
    decider, calls = _counting_decider(value=0)
    change = _added_step_change()
    result = await apply_structure_change(
        change, proposal=_proposal(), suite=_suite(), decider=decider,
        pacing=_pacing(), human_confirmed=True)

    assert result.applied is True
    assert result.reason == "applied"
    assert calls["n"] == 1
    assert result.gate_report is not None
    assert result.gate_report.approved is True
    assert result.rollback == change.old_playbook


# ---------------------------------------------------------------- 人审 / 限速 / L-X


async def test_human_not_confirmed_raises_and_gate_not_run():
    decider, calls = _counting_decider()
    change = _added_step_change()
    with pytest.raises(RSIPermissionError, match="human"):
        await apply_structure_change(
            change, proposal=_proposal(), suite=_suite(), decider=decider,
            pacing=_pacing(), human_confirmed=False)
    assert calls["n"] == 0


async def test_pacing_violation_raises_and_gate_not_run():
    decider, calls = _counting_decider()
    change = _added_step_change()
    ctx = PacingContext(
        policy=PacingPolicy(weekly_cap=10), now=datetime(2026, 1, 1),
        env="sim", history=(
            DeploymentRecord(playbook_id=change.old_playbook.id, env="sim",
                             deployed_at=datetime(2026, 1, 1)),))
    with pytest.raises(RSIPermissionError):
        await apply_structure_change(
            change, proposal=_proposal(), suite=_suite(), decider=decider,
            pacing=ctx, human_confirmed=True)
    assert calls["n"] == 0


async def test_weekly_cap_violation_raises_and_gate_not_run():
    decider, calls = _counting_decider()
    change = _added_step_change()
    ctx = PacingContext(
        policy=PacingPolicy(weekly_cap=1), now=datetime(2026, 1, 5),
        env="sim", history=(
            DeploymentRecord(playbook_id="alpha.play.other", env="sim",
                             deployed_at=datetime(2026, 1, 4)),))
    with pytest.raises(RSIPermissionError):
        await apply_structure_change(
            change, proposal=_proposal(), suite=_suite(), decider=decider,
            pacing=ctx, human_confirmed=True)
    assert calls["n"] == 0


async def test_protected_resource_proposal_is_refused():
    decider, calls = _counting_decider()
    change = _added_step_change()
    with pytest.raises(RSIPermissionError, match="protected resource"):
        await apply_structure_change(
            change, proposal=_proposal(resource=ProtectedResource.GUARDRAILS),
            suite=_suite(), decider=decider, pacing=_pacing(),
            human_confirmed=True)
    assert calls["n"] == 0


async def test_loosen_proposal_is_refused():
    decider, calls = _counting_decider()
    change = _added_step_change()
    with pytest.raises(RSIPermissionError):
        await apply_structure_change(
            change, proposal=_proposal(kind=RSIChangeKind.LOOSEN),
            suite=_suite(), decider=decider, pacing=_pacing(),
            human_confirmed=True)
    assert calls["n"] == 0


# ---------------------------------------------------------------- eval 门禁红


async def test_gate_red_returns_not_applied():
    decider, calls = _counting_decider(value=0)
    change = _added_step_change()
    result = await apply_structure_change(
        change, proposal=_proposal(), suite=_suite(passing=False),
        decider=decider, pacing=_pacing(), human_confirmed=True)
    assert result.applied is False
    assert result.reason == "eval_gate_failed"
    assert result.rollback is None
    assert calls["n"] == 1  # gate 跑过（红），只是没通过


# ------------------------------------------------------- 3B2-3b：注册表接线


def _registry_requiring_approval() -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(ToolSpec(
        name="alpha.thing.adjust", version=1, domain="alpha",
        description="adjust the alpha thing (test-only)",
        input_schema={"type": "object", "properties": {}},
        output_schema={"type": "object"},
        risk="high", approval=ApprovalRule.mandatory(),
        reversibility="reversible",
        idempotency_key="alpha-thing-adjust-{run_id}"))
    return registry


async def test_registry_present_and_missing_approval_fails_gate_for_real():
    """TASK 3B2-3b：``apply_structure_change`` 把 ``registry``/``policy``
    透传给 ``gate_change``。工具契约要求强制审批但 decider 没拿到审批时，
    真实注册表推导必须把 gate 判红；不接 registry 时同一个 decider 反而
    能过——证明红是 registry 接线的效果。"""
    async def unapproved_decider(snapshot):
        return DecisionRecord(action="alpha.thing.adjust",
                              variables={"value": 0}, approval_obtained=False)

    change = _added_step_change()
    result = await apply_structure_change(
        change, proposal=_proposal(), suite=_suite(),
        decider=unapproved_decider, pacing=_pacing(), human_confirmed=True,
        registry=_registry_requiring_approval())
    assert result.applied is False
    assert result.reason == "eval_gate_failed"

    baseline = await apply_structure_change(
        _added_step_change(), proposal=_proposal(), suite=_suite(),
        decider=unapproved_decider, pacing=_pacing(), human_confirmed=True)
    assert baseline.applied is True


# ---------------------------------------------------------------- 门禁前置分歧


async def test_gate_precheck_divergence_raises_contract_error(monkeypatch):
    """本模块自己的人审硬检查已经保证到达 gate_change 时该前置条件必然
    满足；若 gate_change 仍给出前置拒绝，说明两处判定分歧了，必须响，
    不能包装成一次普通的「门禁未过」（同 apply.py 步骤 5 / code_path.py
    步骤 4）。"""
    from agent.engine.rsi import structure_path

    async def _fake_gate_change(descriptor, suite, decider, *,
                                human_approved=False, sandbox_passed=None,
                                perturbation=None, registry=None, policy=None):
        return ChangeGateReport(approved=False, reason="human_review_required",
                                descriptor=descriptor, eval_report=None)

    monkeypatch.setattr(structure_path, "gate_change", _fake_gate_change)

    decider, calls = _counting_decider()
    change = _added_step_change()
    with pytest.raises(ContractError, match="diverged"):
        await structure_path.apply_structure_change(
            change, proposal=_proposal(), suite=_suite(), decider=decider,
            pacing=_pacing(), human_confirmed=True)


# ---------------------------------------------------------------- 引擎纯度


def test_engine_module_does_not_import_packs_or_runtime():
    src = Path("../agent/engine/rsi/structure_path.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("app.packs"), alias.name
                assert not alias.name.startswith("app.runtime"), alias.name
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            assert not module.startswith("app.packs"), module
            assert not module.startswith("app.runtime"), module
