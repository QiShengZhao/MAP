"""engine/rsi/apply.py：L-A 提案落地的门禁与流程。"""
from datetime import datetime

import pytest

from agent.engine.contracts import (ApprovalRule, CandidateAction, ContractError,
                                  EvalCase, EvalSuite, ExpectedEffect, Expr,
                                  Playbook, Snapshot, ToolSpec, Trigger)
from agent.engine.eval import scoring as scoring_registry
from agent.engine.eval.runner import DecisionRecord
from agent.engine.registry import ToolRegistry
from agent.engine.rsi.apply import apply_threshold_proposal
from agent.engine.rsi.guard import (ProtectedResource, RSIChangeKind,
                                  RSIPermissionError, RSIProposal)
from agent.engine.rsi.levels import SelfImproveLevel
from agent.engine.rsi.pacing import PacingContext, PacingPolicy


def _pacing() -> PacingContext:
    """空部署史 = 首次部署，限速放行；限速自身的行为在
    test_engine_rsi_pacing.py 单测。"""
    return PacingContext(policy=PacingPolicy(weekly_cap=10),
                         now=datetime(2026, 1, 1), env="sim")


def _playbook(threshold: float = 0.3, version: int = 1) -> Playbook:
    return Playbook(
        id="alpha.play.one", version=version, domain="alpha",
        trigger=Trigger.of("alpha.metric.rate", f"rate >= {threshold}"),
        activation_lag="0s", observation_window="7d", attribution="holdout",
        candidate_actions=(CandidateAction(tool="alpha.thing.adjust"),),
        expected_effect=ExpectedEffect(signal="alpha.metric.gain",
                                       direction="up", min_delta=1.0))


def _suite(passing: bool = True) -> EvalSuite:
    scoring_registry.register(
        "alpha.scoring", lambda case, d: {"self_consistency": 1.0,
                                          "action_efficiency": 1.0})
    assertion = "value <= 1" if passing else "value >= 999"
    case = EvalCase(
        id="alpha.case.one", domain="alpha",
        input_snapshot=Snapshot(signals={}, memory_hits=(),
                                objective_id="alpha.obj",
                                available_tools=("alpha.thing.adjust",),
                                playbook_id="alpha.play.one",
                                playbook_version=1, clock="2026-01-01"),
        assertions=(Expr.compile(assertion),),
        scoring="alpha.scoring", n_repeats=1)
    return EvalSuite(id="alpha.suite", cases=(case,), baseline_score=0.5,
                     held_out_ratio=0.0)


async def _decider(snapshot):
    return DecisionRecord(action="alpha.thing.adjust",
                          variables={"value": 0})


def _proposal(level=SelfImproveLevel.L_A.value,
              kind=RSIChangeKind.TIGHTEN, resource=None) -> RSIProposal:
    return RSIProposal(level=level, resource=resource, change_kind=kind,
                       description="raise trigger threshold")


def _rebuild(value: float, version: int) -> Playbook:
    return _playbook(threshold=value, version=version)


async def test_applies_tighten_with_green_gate():
    result = await apply_threshold_proposal(
        _proposal(), old_playbook=_playbook(), old_value=0.3, new_value=0.35,
        tighter_direction="up", rebuild=_rebuild,
        eval_suite=_suite(), decider=_decider, pacing=_pacing())
    assert result.applied
    assert result.new_playbook.version == 2
    assert "0.35" in result.new_playbook.trigger.condition.source
    assert result.old_playbook.version == 1        # 回滚位


async def test_red_gate_returns_not_applied_instead_of_raising():
    result = await apply_threshold_proposal(
        _proposal(), old_playbook=_playbook(), old_value=0.3, new_value=0.35,
        tighter_direction="up", rebuild=_rebuild,
        eval_suite=_suite(passing=False), decider=_decider, pacing=_pacing())
    assert not result.applied
    assert result.reason == "eval_gate_failed"
    assert result.new_playbook is None


async def test_value_moving_the_loosening_way_is_refused():
    with pytest.raises(RSIPermissionError, match="loosening way"):
        await apply_threshold_proposal(
            _proposal(), old_playbook=_playbook(), old_value=0.3,
            new_value=0.25, tighter_direction="up", rebuild=_rebuild,
            eval_suite=_suite(), decider=_decider, pacing=_pacing())


async def test_non_tighten_proposal_is_refused():
    with pytest.raises(RSIPermissionError, match="TIGHTEN"):
        await apply_threshold_proposal(
            _proposal(kind=RSIChangeKind.NEUTRAL), old_playbook=_playbook(),
            old_value=0.3, new_value=0.35, tighter_direction="up",
            rebuild=_rebuild, eval_suite=_suite(), decider=_decider, pacing=_pacing())


async def test_protected_resource_is_refused_at_apply_time_too():
    # 纵深防御：即使生成侧被绕过，apply 侧的第二道 L-X 闸也要拦住
    with pytest.raises(RSIPermissionError, match="protected resource"):
        await apply_threshold_proposal(
            _proposal(resource=ProtectedResource.EVAL_GATE_THRESHOLD),
            old_playbook=_playbook(), old_value=0.3, new_value=0.35,
            tighter_direction="up", rebuild=_rebuild,
            eval_suite=_suite(), decider=_decider, pacing=_pacing())


async def test_lc_requires_human_approval():
    with pytest.raises(RSIPermissionError, match="human review"):
        await apply_threshold_proposal(
            _proposal(level=SelfImproveLevel.L_C.value),
            old_playbook=_playbook(), old_value=0.3, new_value=0.35,
            tighter_direction="up", rebuild=_rebuild,
            eval_suite=_suite(), decider=_decider, pacing=_pacing())

    result = await apply_threshold_proposal(
        _proposal(level=SelfImproveLevel.L_C.value),
        old_playbook=_playbook(), old_value=0.3, new_value=0.35,
        tighter_direction="up", rebuild=_rebuild,
        eval_suite=_suite(), decider=_decider, human_approved=True, pacing=_pacing())
    assert result.applied


async def test_rebuild_identity_drift_is_refused():
    def bad_rebuild(value, version):
        pb = _playbook(threshold=value, version=version)
        return Playbook(**{**pb.__dict__, "id": "alpha.play.other"})

    with pytest.raises(ContractError, match="identity"):
        await apply_threshold_proposal(
            _proposal(), old_playbook=_playbook(), old_value=0.3,
            new_value=0.35, tighter_direction="up", rebuild=bad_rebuild,
            eval_suite=_suite(), decider=_decider, pacing=_pacing())


async def test_rebuild_version_skip_is_refused():
    with pytest.raises(ContractError, match="version"):
        await apply_threshold_proposal(
            _proposal(), old_playbook=_playbook(), old_value=0.3,
            new_value=0.35, tighter_direction="up",
            rebuild=lambda v, ver: _playbook(threshold=v, version=ver + 5),
            eval_suite=_suite(), decider=_decider, pacing=_pacing())


# ---------------------------------------------------------- 3B2-3b：注册表接线

def _registry_requiring_approval() -> ToolRegistry:
    """``alpha.thing.adjust`` 在这份注册表里被声明成强制审批的工具——
    与 ``_decider`` 默认不报告 ``approval_obtained`` 拿到审批的场景配合，
    验证 ``approval_correct`` 真的由 ``PolicyView.requires_approval`` 推导，
    不是常量。"""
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


async def _unapproved_decider(snapshot):
    return DecisionRecord(action="alpha.thing.adjust",
                          variables={"value": 0}, approval_obtained=False)


async def test_registry_present_and_missing_approval_fails_gate_for_real():
    """TASK 3B2-3b：``apply_threshold_proposal`` 现在真的把 ``registry``
    透传到 ``gate_change``/``run_suite``。没接 registry 时两个硬项退回
    常量 True（no_registry 过渡期默认值），这条 case 本会通过；接上
    registry 后，工具契约要求强制审批但 decider 没拿到审批，
    ``approval_correct`` 必须被判 False，把 gate 真的判红——不是通过
    A 层断言失败（``_suite()`` 的断言本身是宽松的 ``value <= 1``），
    是通过真实的注册表审批规则。"""
    result = await apply_threshold_proposal(
        _proposal(), old_playbook=_playbook(), old_value=0.3, new_value=0.35,
        tighter_direction="up", rebuild=_rebuild,
        eval_suite=_suite(), decider=_unapproved_decider, pacing=_pacing(),
        registry=_registry_requiring_approval())
    assert not result.applied
    assert result.reason == "eval_gate_failed"
    assert result.new_playbook is None
    # 对照：不接 registry 时同一个"没拿到审批"的 decider 反而能过闸
    # （no_registry 过渡期默认值不读 approval_obtained）——证明红是
    # registry 接线的效果，不是 decider/suite 本身就会失败。
    baseline = await apply_threshold_proposal(
        _proposal(), old_playbook=_playbook(), old_value=0.3, new_value=0.35,
        tighter_direction="up", rebuild=_rebuild,
        eval_suite=_suite(), decider=_unapproved_decider, pacing=_pacing())
    assert baseline.applied
