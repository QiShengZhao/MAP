"""engine/rsi/text_path.py：L-B 文本级窄通路（docs/phase2/plan.md
§2.4.3 雏形 = 「生成 1 个 prompt 变体 -> Eval 打分 -> 人点确认上线」）。
"""
import ast
from datetime import datetime
from pathlib import Path

import pytest

from agent.engine.contracts import (ApprovalRule, CandidateAction, ContractError,
                                  EvalCase, EvalSuite, ExpectedEffect, Expr,
                                  Playbook, Snapshot, ToolSpec, Trigger)
from agent.engine.eval import scoring as scoring_registry
from agent.engine.eval.runner import DecisionRecord
from agent.engine.registry import ToolRegistry
from agent.engine.rsi.guard import (ProtectedResource, RSIChangeKind,
                                  RSIPermissionError, RSIProposal)
from agent.engine.rsi.levels import SelfImproveLevel
from agent.engine.rsi.pacing import DeploymentRecord, PacingContext, PacingPolicy
from agent.engine.rsi.text_path import PromptVariant, apply_prompt_variant


def _pacing() -> PacingContext:
    return PacingContext(policy=PacingPolicy(weekly_cap=10),
                         now=datetime(2026, 1, 1), env="sim")


def _playbook(version: int = 1) -> Playbook:
    return Playbook(
        id="alpha.play.one", version=version, domain="alpha",
        trigger=Trigger.of("alpha.metric.rate", "rate >= 0.3"),
        activation_lag="0s", observation_window="7d", attribution="holdout",
        candidate_actions=(CandidateAction(tool="alpha.thing.adjust"),),
        expected_effect=ExpectedEffect(signal="alpha.metric.gain",
                                       direction="up", min_delta=1.0))


def _suite(passing: bool = True) -> EvalSuite:
    scoring_registry.register(
        "alpha.text.scoring", lambda case, d: {"self_consistency": 1.0,
                                                "action_efficiency": 1.0})
    assertion = "value <= 1" if passing else "value >= 999"
    case = EvalCase(
        id="alpha.text.case.one", domain="alpha",
        input_snapshot=Snapshot(signals={}, memory_hits=(),
                                objective_id="alpha.obj",
                                available_tools=("alpha.thing.adjust",),
                                playbook_id="alpha.play.one",
                                playbook_version=1, clock="2026-01-01"),
        assertions=(Expr.compile(assertion),),
        scoring="alpha.text.scoring", n_repeats=1)
    return EvalSuite(id="alpha.text.suite", cases=(case,), baseline_score=0.5,
                     held_out_ratio=0.0)


def _variant(version: int = 2, parent_version: int = 1) -> PromptVariant:
    return PromptVariant(prompt_id="alpha.prompt.one", version=version,
                         parent_version=parent_version,
                         text="be extra gentle about it")


def _proposal(resource=None,
              kind=RSIChangeKind.NEUTRAL) -> RSIProposal:
    return RSIProposal(level=SelfImproveLevel.L_B.value, resource=resource,
                       change_kind=kind, description="soften cart wording")


def _counting_decider(value: int = 0):
    calls = {"n": 0}

    async def _d(snapshot):
        calls["n"] += 1
        return DecisionRecord(action="alpha.thing.adjust",
                              variables={"value": value})

    return _d, calls


# ---------------------------------------------------------------- happy path


async def test_happy_path_applies_with_correct_rollback_position():
    decider, calls = _counting_decider(value=0)
    result = await apply_prompt_variant(
        _variant(version=2, parent_version=1), proposal=_proposal(),
        suite=_suite(), decider=decider, pacing=_pacing(),
        playbook=_playbook(), human_confirmed=True)

    assert result.applied is True
    assert result.reason == "applied"
    assert result.rollback_to_version == 1
    assert result.variant.version == 2
    assert calls["n"] == 1
    assert result.gate_report is not None
    assert result.gate_report.approved is True


# ---------------------------------------------------------------- 拒绝语义


async def test_human_confirmed_false_raises_loudly_and_gate_not_run():
    decider, calls = _counting_decider()
    with pytest.raises(RSIPermissionError, match="human"):
        await apply_prompt_variant(
            _variant(), proposal=_proposal(), suite=_suite(),
            decider=decider, pacing=_pacing(), playbook=_playbook(),
            human_confirmed=False)
    assert calls["n"] == 0  # gate_change 没跑，eval 没执行


async def test_pacing_violation_raises_and_gate_not_run():
    decider, calls = _counting_decider()
    history_playbook = _playbook()
    ctx = PacingContext(
        policy=PacingPolicy(weekly_cap=10), now=datetime(2026, 1, 1),
        env="sim", history=(
            DeploymentRecord(playbook_id=history_playbook.id, env="sim",
                             deployed_at=datetime(2026, 1, 1)),))
    with pytest.raises(RSIPermissionError):
        await apply_prompt_variant(
            _variant(), proposal=_proposal(), suite=_suite(),
            decider=decider, pacing=ctx, playbook=history_playbook,
            human_confirmed=True)
    assert calls["n"] == 0


async def test_protected_resource_proposal_is_refused():
    decider, calls = _counting_decider()
    with pytest.raises(RSIPermissionError, match="protected resource"):
        await apply_prompt_variant(
            _variant(),
            proposal=_proposal(resource=ProtectedResource.EVAL_GATE_THRESHOLD),
            suite=_suite(), decider=decider, pacing=_pacing(),
            playbook=_playbook(), human_confirmed=True)
    assert calls["n"] == 0


async def test_gate_red_returns_not_applied():
    # _suite(passing=False) asserts value >= 999; a decider reporting 0
    # fails the A-layer assertion, so the eval gate goes red.
    decider, calls = _counting_decider(value=0)
    result = await apply_prompt_variant(
        _variant(), proposal=_proposal(), suite=_suite(passing=False),
        decider=decider, pacing=_pacing(), playbook=_playbook(),
        human_confirmed=True)
    assert result.applied is False
    assert result.reason == "eval_gate_failed"
    assert result.rollback_to_version is None
    assert calls["n"] == 1  # gate 跑过（红），只是没通过


# ---------------------------------------------------------------- 3B2-3b：注册表接线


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
    """TASK 3B2-3b：``apply_prompt_variant`` 把 ``registry``/``policy``
    透传给 ``gate_change``。工具契约要求强制审批但 decider 没拿到审批时，
    真实注册表推导必须把 gate 判红；不接 registry 时同一个 decider（同一
    份 ``_suite()``，A 层断言本身宽松）反而能过——证明红是 registry 接线
    的效果。"""
    async def unapproved_decider(snapshot):
        return DecisionRecord(action="alpha.thing.adjust",
                              variables={"value": 0}, approval_obtained=False)

    result = await apply_prompt_variant(
        _variant(), proposal=_proposal(), suite=_suite(),
        decider=unapproved_decider, pacing=_pacing(), playbook=_playbook(),
        human_confirmed=True, registry=_registry_requiring_approval())
    assert result.applied is False
    assert result.reason == "eval_gate_failed"
    assert result.rollback_to_version is None

    baseline = await apply_prompt_variant(
        _variant(), proposal=_proposal(), suite=_suite(),
        decider=unapproved_decider, pacing=_pacing(), playbook=_playbook(),
        human_confirmed=True)
    assert baseline.applied is True


# ---------------------------------------------------------------- 版本谱系


def test_version_must_equal_parent_plus_one():
    with pytest.raises(ContractError, match="lineage"):
        PromptVariant(prompt_id="alpha.prompt.one", version=3,
                     parent_version=1, text="bad lineage")


def test_base_prompt_parent_version_zero_is_valid():
    variant = PromptVariant(prompt_id="alpha.prompt.one", version=1,
                            parent_version=0, text="base wording")
    assert variant.version == 1
    assert variant.parent_version == 0


# ---------------------------------------------------------------- 引擎纯度


def test_engine_module_does_not_import_packs():
    src = Path("../agent/engine/rsi/text_path.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("app.packs"), alias.name
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            assert not module.startswith("app.packs"), module


# ---------------------------------------------------------------- commerce 端到端


async def test_commerce_run_lb_round_end_to_end_applied():
    from MAPstore.packs.commerce.prompt_variants import run_lb_round

    result = await run_lb_round(human_confirmed=True)
    assert result.applied is True
    assert result.reason == "applied"
    assert result.variant.version == 2
    assert result.rollback_to_version == 1


async def test_commerce_run_lb_round_without_confirmation_raises():
    from MAPstore.packs.commerce.prompt_variants import run_lb_round

    with pytest.raises(RSIPermissionError, match="human"):
        await run_lb_round(human_confirmed=False)
