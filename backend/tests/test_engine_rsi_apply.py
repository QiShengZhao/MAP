"""engine/rsi/apply.py：L-A 提案落地的门禁与流程。"""
from datetime import datetime

import pytest

from app.engine.contracts import (ApprovalRule, CandidateAction, ContractError,
                                  EvalCase, EvalSuite, ExpectedEffect, Expr,
                                  Playbook, Snapshot, Trigger)
from app.engine.eval import scoring as scoring_registry
from app.engine.eval.runner import DecisionRecord
from app.engine.rsi.apply import apply_threshold_proposal
from app.engine.rsi.guard import (ProtectedResource, RSIChangeKind,
                                  RSIPermissionError, RSIProposal)
from app.engine.rsi.levels import SelfImproveLevel
from app.engine.rsi.pacing import PacingContext, PacingPolicy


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
