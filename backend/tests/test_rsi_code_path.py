"""engine/rsi/code_path.py：L-D 代码级窄通路（docs/phase2/plan.md §2.4
「上新工具/新代码」= levels.py 里唯一强制沙箱+单测的层级）。

与 ``test_engine_rsi_text_path.py`` 同构造方式：域无关的假工具/假剧本/
假 decider，只验证编排本身的门禁次序与失败通道，不涉及任何真实业务
语义。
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
from agent.engine.rsi.code_path import (SandboxReport, ToolCodeApplyResult,
                                      ToolCodeChange, ToolRollback,
                                      apply_tool_code_change)
from agent.engine.rsi.guard import (ProtectedResource, RSIChangeKind,
                                  RSIPermissionError, RSIProposal)
from agent.engine.rsi.levels import SelfImproveLevel
from agent.engine.rsi.pacing import DeploymentRecord, PacingContext, PacingPolicy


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


def _tool(name: str = "alpha.thing.adjust", version: int = 1) -> ToolSpec:
    return ToolSpec(
        name=name, version=version, domain="alpha", description="x",
        input_schema={}, output_schema={}, risk="medium",
        approval=ApprovalRule.never(), reversibility="reversible",
        idempotency_key="{run_id}:{name}")


def _suite(passing: bool = True) -> EvalSuite:
    scoring_registry.register(
        "alpha.code.scoring", lambda case, d: {"self_consistency": 1.0,
                                                "action_efficiency": 1.0})
    assertion = "value <= 1" if passing else "value >= 999"
    case = EvalCase(
        id="alpha.code.case.one", domain="alpha",
        input_snapshot=Snapshot(signals={}, memory_hits=(),
                                objective_id="alpha.obj",
                                available_tools=("alpha.thing.adjust",),
                                playbook_id="alpha.play.one",
                                playbook_version=1, clock="2026-01-01"),
        assertions=(Expr.compile(assertion),),
        scoring="alpha.code.scoring", n_repeats=1)
    return EvalSuite(id="alpha.code.suite", cases=(case,), baseline_score=0.5,
                     held_out_ratio=0.0)


def _sandbox(passed: bool = True, tests_run: int = 3) -> SandboxReport:
    return SandboxReport(passed=passed, tests_run=tests_run,
                         log_excerpt="3 passed in 0.42s",
                         sandbox_backend="local")


def _change(version: int = 1, old_tool=None) -> ToolCodeChange:
    return ToolCodeChange(new_tool=_tool(version=version), old_tool=old_tool)


def _proposal(resource=None, kind=RSIChangeKind.NEUTRAL) -> RSIProposal:
    return RSIProposal(level=SelfImproveLevel.L_D.value, resource=resource,
                       change_kind=kind, description="ship new tool code")


def _counting_decider(value: int = 0):
    calls = {"n": 0}

    async def _d(snapshot):
        calls["n"] += 1
        return DecisionRecord(action="alpha.thing.adjust",
                              variables={"value": value})

    return _d, calls


# ---------------------------------------------------------------- happy path


async def test_happy_path_new_tool_applies_with_deregister_rollback():
    decider, calls = _counting_decider(value=0)
    result = await apply_tool_code_change(
        _change(version=1), sandbox=_sandbox(), proposal=_proposal(),
        suite=_suite(), decider=decider, pacing=_pacing(),
        playbook=_playbook(), human_confirmed=True)

    assert result.applied is True
    assert result.reason == "applied"
    assert calls["n"] == 1
    assert result.gate_report is not None
    assert result.gate_report.approved is True
    assert isinstance(result.rollback, ToolRollback)
    assert result.rollback.old_tool is None
    assert result.rollback.deregister_tool == "alpha.thing.adjust"


async def test_happy_path_replacement_applies_with_restore_rollback():
    old = _tool(version=1)
    decider, calls = _counting_decider(value=0)
    change = ToolCodeChange(new_tool=_tool(version=2), old_tool=old)
    result = await apply_tool_code_change(
        change, sandbox=_sandbox(), proposal=_proposal(),
        suite=_suite(), decider=decider, pacing=_pacing(),
        playbook=_playbook(), human_confirmed=True)

    assert result.applied is True
    assert result.rollback.old_tool == old
    assert result.rollback.deregister_tool is None


# ---------------------------------------------------------------- 沙箱证据


async def test_missing_sandbox_report_raises_and_gate_not_run():
    decider, calls = _counting_decider()
    with pytest.raises(RSIPermissionError, match="sandbox"):
        await apply_tool_code_change(
            _change(), sandbox=None, proposal=_proposal(), suite=_suite(),
            decider=decider, pacing=_pacing(), playbook=_playbook(),
            human_confirmed=True)
    assert calls["n"] == 0


async def test_sandbox_not_passed_raises_and_gate_not_run():
    decider, calls = _counting_decider()
    with pytest.raises(RSIPermissionError, match="sandbox"):
        await apply_tool_code_change(
            _change(), sandbox=_sandbox(passed=False), proposal=_proposal(),
            suite=_suite(), decider=decider, pacing=_pacing(),
            playbook=_playbook(), human_confirmed=True)
    assert calls["n"] == 0


def test_sandbox_report_rejects_passed_with_zero_tests():
    """跑过沙箱但一个测试都没跑，不算过——构造期即拒。"""
    with pytest.raises(ContractError, match="tests_run"):
        SandboxReport(passed=True, tests_run=0, log_excerpt="",
                     sandbox_backend="local")


def test_sandbox_report_rejects_negative_tests_run():
    with pytest.raises(ContractError):
        SandboxReport(passed=False, tests_run=-1, log_excerpt="",
                     sandbox_backend="local")


def test_sandbox_report_accepts_failed_run_with_zero_tests():
    """passed=False 时 tests_run=0 是合法的——「压根没跑起来」也是一种
    失败证词，跟「跑了但没通过」都属于「不达标」，不该在构造期就被拒。"""
    report = SandboxReport(passed=False, tests_run=0, log_excerpt="boot failed",
                           sandbox_backend="local")
    assert report.passed is False


# ---------------------------------------------------------------- 人审 / 限速 / L-X


async def test_human_not_confirmed_raises_and_gate_not_run():
    decider, calls = _counting_decider()
    with pytest.raises(RSIPermissionError, match="human"):
        await apply_tool_code_change(
            _change(), sandbox=_sandbox(), proposal=_proposal(),
            suite=_suite(), decider=decider, pacing=_pacing(),
            playbook=_playbook(), human_confirmed=False)
    assert calls["n"] == 0


async def test_pacing_violation_raises_and_gate_not_run():
    decider, calls = _counting_decider()
    history_playbook = _playbook()
    ctx = PacingContext(
        policy=PacingPolicy(weekly_cap=10), now=datetime(2026, 1, 1),
        env="sim", history=(
            DeploymentRecord(playbook_id=history_playbook.id, env="sim",
                             deployed_at=datetime(2026, 1, 1)),))
    with pytest.raises(RSIPermissionError):
        await apply_tool_code_change(
            _change(), sandbox=_sandbox(), proposal=_proposal(),
            suite=_suite(), decider=decider, pacing=ctx,
            playbook=history_playbook, human_confirmed=True)
    assert calls["n"] == 0


async def test_weekly_cap_violation_raises_and_gate_not_run():
    decider, calls = _counting_decider()
    ctx = PacingContext(
        policy=PacingPolicy(weekly_cap=1), now=datetime(2026, 1, 5),
        env="sim", history=(
            DeploymentRecord(playbook_id="alpha.play.other", env="sim",
                             deployed_at=datetime(2026, 1, 4)),))
    with pytest.raises(RSIPermissionError):
        await apply_tool_code_change(
            _change(), sandbox=_sandbox(), proposal=_proposal(),
            suite=_suite(), decider=decider, pacing=ctx,
            playbook=_playbook(), human_confirmed=True)
    assert calls["n"] == 0


async def test_protected_resource_proposal_is_refused():
    decider, calls = _counting_decider()
    with pytest.raises(RSIPermissionError, match="protected resource"):
        await apply_tool_code_change(
            _change(), sandbox=_sandbox(),
            proposal=_proposal(resource=ProtectedResource.GUARDRAILS),
            suite=_suite(), decider=decider, pacing=_pacing(),
            playbook=_playbook(), human_confirmed=True)
    assert calls["n"] == 0


async def test_loosen_proposal_is_refused():
    decider, calls = _counting_decider()
    with pytest.raises(RSIPermissionError):
        await apply_tool_code_change(
            _change(), sandbox=_sandbox(),
            proposal=_proposal(kind=RSIChangeKind.LOOSEN),
            suite=_suite(), decider=decider, pacing=_pacing(),
            playbook=_playbook(), human_confirmed=True)
    assert calls["n"] == 0


# ---------------------------------------------------------------- eval 门禁红


async def test_gate_red_returns_not_applied():
    decider, calls = _counting_decider(value=0)
    result = await apply_tool_code_change(
        _change(), sandbox=_sandbox(), proposal=_proposal(),
        suite=_suite(passing=False), decider=decider, pacing=_pacing(),
        playbook=_playbook(), human_confirmed=True)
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
    """TASK 3B2-3b：``apply_tool_code_change`` 把 ``registry``/``policy``
    透传给 ``gate_change``。``suite``/``decider`` 复用的是既有生产工具表
    （不是即将上线的 ``change.new_tool``），工具契约要求强制审批但 decider
    没拿到审批时，真实注册表推导必须把 gate 判红；不接 registry 时同一个
    decider 反而能过——证明红是 registry 接线的效果。"""
    async def unapproved_decider(snapshot):
        return DecisionRecord(action="alpha.thing.adjust",
                              variables={"value": 0}, approval_obtained=False)

    result = await apply_tool_code_change(
        _change(), sandbox=_sandbox(), proposal=_proposal(),
        suite=_suite(), decider=unapproved_decider, pacing=_pacing(),
        playbook=_playbook(), human_confirmed=True,
        registry=_registry_requiring_approval())
    assert result.applied is False
    assert result.reason == "eval_gate_failed"

    baseline = await apply_tool_code_change(
        _change(), sandbox=_sandbox(), proposal=_proposal(),
        suite=_suite(), decider=unapproved_decider, pacing=_pacing(),
        playbook=_playbook(), human_confirmed=True)
    assert baseline.applied is True


# ---------------------------------------------------------------- 门禁前置分歧


async def test_gate_precheck_divergence_raises_contract_error(monkeypatch):
    """本模块自己的沙箱/人审硬检查已经保证到达 gate_change 时两个前置
    条件必然满足；若 gate_change 仍给出前置拒绝，说明两处判定分歧了，
    必须响，不能包装成一次普通的「门禁未过」（同 apply.py 步骤 5）。"""
    from agent.engine.rsi import code_path

    async def _fake_gate_change(descriptor, suite, decider, *,
                                human_approved=False, sandbox_passed=None,
                                perturbation=None, registry=None, policy=None):
        return ChangeGateReport(approved=False, reason="human_review_required",
                                descriptor=descriptor, eval_report=None)

    monkeypatch.setattr(code_path, "gate_change", _fake_gate_change)

    decider, calls = _counting_decider()
    with pytest.raises(ContractError, match="diverged"):
        await code_path.apply_tool_code_change(
            _change(), sandbox=_sandbox(), proposal=_proposal(),
            suite=_suite(), decider=decider, pacing=_pacing(),
            playbook=_playbook(), human_confirmed=True)


# ---------------------------------------------------------------- 版本谱系


def test_new_tool_without_old_tool_must_be_version_one():
    with pytest.raises(ContractError, match="version"):
        ToolCodeChange(new_tool=_tool(version=2), old_tool=None)


def test_replacement_version_must_bump_by_exactly_one():
    with pytest.raises(ContractError, match="lineage"):
        ToolCodeChange(new_tool=_tool(version=3), old_tool=_tool(version=1))


def test_replacement_must_keep_same_tool_identity():
    with pytest.raises(ContractError, match="different tool"):
        ToolCodeChange(new_tool=_tool(name="alpha.other.act", version=2),
                       old_tool=_tool(name="alpha.thing.adjust", version=1))


def test_valid_new_tool_change_constructs():
    change = ToolCodeChange(new_tool=_tool(version=1), old_tool=None)
    assert change.old_tool is None


def test_valid_replacement_change_constructs():
    change = ToolCodeChange(new_tool=_tool(version=2),
                            old_tool=_tool(version=1))
    assert change.old_tool.version == 1


# ---------------------------------------------------------------- 回滚位诚实性


def test_tool_rollback_rejects_both_set():
    with pytest.raises(ContractError):
        ToolRollback(old_tool=_tool(), deregister_tool="alpha.thing.adjust")


def test_tool_rollback_rejects_neither_set():
    with pytest.raises(ContractError):
        ToolRollback(old_tool=None, deregister_tool=None)


# ---------------------------------------------------------------- 引擎纯度


def test_engine_module_does_not_import_packs_or_runtime():
    src = Path("../agent/engine/rsi/code_path.py").read_text(encoding="utf-8")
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
