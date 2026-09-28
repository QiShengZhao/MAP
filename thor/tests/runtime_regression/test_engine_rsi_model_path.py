"""engine/rsi/model_path.py：L-A 模型选路配置窄通路。

补的是「change_gate.py 从落地起就支持 ChangeType.MODEL，但全仓没有任何
一条 apply 通路真的构造过一次 MODEL 改动」这个缺口——闸有，路没有。
本文件的合龙测试同 ``test_engine_rsi_text_path.py``/``test_rsi_code_path.
py`` 同构造方式：域无关的假剧本/假 decider，只验证编排本身的门禁次序
与失败通道，不涉及任何真实业务语义或 ``app.runtime.model_router``。
"""
import ast
from datetime import datetime
from pathlib import Path

import pytest

from thor.engine.contracts import (ApprovalRule, CandidateAction, ContractError,
                                  EvalCase, EvalSuite, ExpectedEffect, Expr,
                                  Playbook, Snapshot, ToolSpec, Trigger)
from thor.engine.eval import scoring as scoring_registry
from thor.engine.eval.change_gate import ChangeGateReport
from thor.engine.eval.runner import DecisionRecord
from thor.engine.registry import ToolRegistry
from thor.engine.rsi.deployment_history import InMemoryDeploymentHistoryRepo
from thor.engine.rsi.guard import (ProtectedResource, RSIChangeKind,
                                  RSIPermissionError, RSIProposal)
from thor.engine.rsi.model_path import (ModelRouteApplyResult,
                                       ModelRouteChange,
                                       apply_model_route_change)
from thor.engine.rsi.pacing import DeploymentRecord, PacingContext, PacingPolicy


def _pacing(history=()) -> PacingContext:
    return PacingContext(policy=PacingPolicy(weekly_cap=10),
                         now=datetime(2026, 1, 1), env="sim",
                         history=tuple(history))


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
        "alpha.model_path.scoring",
        lambda case, d: {"self_consistency": 1.0, "action_efficiency": 1.0})
    assertion = "value <= 1" if passing else "value >= 999"
    case = EvalCase(
        id="alpha.model_path.case", domain="alpha",
        input_snapshot=Snapshot(signals={}, memory_hits=(),
                                objective_id="alpha.obj",
                                available_tools=("alpha.thing.adjust",),
                                playbook_id="alpha.play.one",
                                playbook_version=1, clock="2026-01-01"),
        assertions=(Expr.compile(assertion),),
        scoring="alpha.model_path.scoring", n_repeats=1)
    return EvalSuite(id="alpha.model_path.suite", cases=(case,),
                     baseline_score=0.5, held_out_ratio=0.0)


def _counting_decider():
    calls = []

    async def decider(snapshot):
        calls.append(1)
        return DecisionRecord(action="alpha.thing.adjust",
                              variables={"value": 0})
    return decider, calls


def _proposal(resource=None, description="switch decider model"
             ) -> RSIProposal:
    return RSIProposal(level="L-A", resource=resource,
                       change_kind=RSIChangeKind.NEUTRAL,
                       description=description)


def _change(old="alpha.model.v1", new="alpha.model.v2") -> ModelRouteChange:
    return ModelRouteChange(target="alpha.decider.model",
                            old_model_id=old, new_model_id=new)


# ---------------------------------------------------------------- 构造期校验


def test_change_requires_non_empty_target():
    with pytest.raises(ContractError, match="target"):
        ModelRouteChange(target="", old_model_id="a", new_model_id="b")


def test_change_requires_non_empty_model_ids():
    with pytest.raises(ContractError, match="non-empty"):
        ModelRouteChange(target="t", old_model_id="", new_model_id="b")


def test_change_rejects_noop():
    with pytest.raises(ContractError, match="nothing to change"):
        ModelRouteChange(target="t", old_model_id="same", new_model_id="same")


# ---------------------------------------------------------------- 门禁次序


async def test_pacing_blocks_before_decider_runs():
    """限速违规必须先于 eval 拦截——decider 一次都不该被调用。"""
    decider, calls = _counting_decider()
    history = (DeploymentRecord(playbook_id="alpha.play.one", env="sim",
                                deployed_at=datetime(2025, 12, 31)),)
    with pytest.raises(RSIPermissionError):
        await apply_model_route_change(
            _change(), proposal=_proposal(), suite=_suite(), decider=decider,
            pacing=_pacing(history), playbook=_playbook())
    assert not calls


async def test_protected_resource_is_refused():
    decider, calls = _counting_decider()
    with pytest.raises(RSIPermissionError, match="protected resource"):
        await apply_model_route_change(
            _change(),
            proposal=_proposal(resource=ProtectedResource.EVAL_GATE_THRESHOLD),
            suite=_suite(), decider=decider, pacing=_pacing(),
            playbook=_playbook())
    assert not calls


async def test_applies_with_green_gate():
    decider, calls = _counting_decider()
    result = await apply_model_route_change(
        _change(), proposal=_proposal(), suite=_suite(), decider=decider,
        pacing=_pacing(), playbook=_playbook())
    assert isinstance(result, ModelRouteApplyResult)
    assert result.applied
    assert result.reason == "applied"
    assert result.rollback_to_model_id == "alpha.model.v1"
    assert len(calls) == 1


async def test_red_gate_returns_not_applied_instead_of_raising():
    decider, calls = _counting_decider()
    result = await apply_model_route_change(
        _change(), proposal=_proposal(), suite=_suite(passing=False),
        decider=decider, pacing=_pacing(), playbook=_playbook())
    assert not result.applied
    assert result.reason == "eval_gate_failed"
    assert result.rollback_to_model_id is None


async def test_no_human_review_required_for_model_level():
    """MODEL 唯一映射到 L-A，不在 REQUIRES_HUMAN_REVIEW 里——不传
    human_approved 也应该能过闸（与 apply.py 的 L-A 默认自动档同精神）。"""
    decider, calls = _counting_decider()
    result = await apply_model_route_change(
        _change(), proposal=_proposal(), suite=_suite(), decider=decider,
        pacing=_pacing(), playbook=_playbook())
    assert result.applied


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
    """TASK 3B2-3b：``apply_model_route_change`` 现在也接受 ``registry``/
    ``policy`` 并透传给 ``gate_change``。全仓目前没有任何 domain pack 真
    的调用这条通路（模块 docstring「缺口是什么」一节），但透传本身的
    正确性不依赖有没有真实调用点——直接构造一份要求强制审批的注册表，
    验证 decider 没拿到审批时 gate 真的判红，且未传 registry 时同一个
    decider 反而能过（no_registry 过渡期默认值不读 approval_obtained）。
    """
    async def unapproved_decider(snapshot):
        return DecisionRecord(action="alpha.thing.adjust",
                              variables={"value": 0}, approval_obtained=False)

    result = await apply_model_route_change(
        _change(), proposal=_proposal(), suite=_suite(),
        decider=unapproved_decider, pacing=_pacing(), playbook=_playbook(),
        registry=_registry_requiring_approval())
    assert not result.applied
    assert result.reason == "eval_gate_failed"

    baseline = await apply_model_route_change(
        _change(), proposal=_proposal(), suite=_suite(),
        decider=unapproved_decider, pacing=_pacing(), playbook=_playbook())
    assert baseline.applied


# ---------------------------------------------------------------- 历史写回


async def test_history_repo_records_successful_apply():
    decider, _ = _counting_decider()
    repo = InMemoryDeploymentHistoryRepo()
    result = await apply_model_route_change(
        _change(), proposal=_proposal(), suite=_suite(), decider=decider,
        pacing=_pacing(), playbook=_playbook(), history_repo=repo)
    assert result.applied
    history = await repo.history(env="sim")
    assert len(history) == 1
    assert history[0].playbook_id == "alpha.play.one"
    assert history[0].level == "L-A"


async def test_no_history_repo_means_no_persistence():
    """缺省不传 history_repo：不持久化，行为与本参数引入前完全一致。"""
    decider, _ = _counting_decider()
    result = await apply_model_route_change(
        _change(), proposal=_proposal(), suite=_suite(), decider=decider,
        pacing=_pacing(), playbook=_playbook())
    assert result.applied  # 没有 history_repo 时不报错，静默跳过写回


# ---------------------------------------------------------------- 引擎纯度


def test_engine_module_does_not_import_packs_or_runtime():
    src = (Path(__file__).resolve().parents[2] / "engine/rsi/model_path.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("thor.packs"), alias.name
                assert not alias.name.startswith("thor.runtime"), alias.name
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            assert not module.startswith("thor.packs"), module
            assert not module.startswith("thor.runtime"), module
