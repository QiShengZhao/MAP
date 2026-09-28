"""engine/rsi/optimization_adapters.py：L-A/L-B 现有通路迁入为前两个 Job
实现（3C0-2）。

行为不变的证明分两半：本文件断言「包一层之后，wrapped 通路的既有语义
原样保留」（绿闸 applied / 红闸 not-applied / L-X 抛异常 / 限速抛异常 /
L-B 无人点确认抛异常，与 test_engine_rsi_apply.py、
test_engine_rsi_text_path.py 的对应用例一一对应）；另一半是那两个既有
测试文件本身继续全绿（adapter 不改 wrapped 函数的调用点语义）。

Job 侧断言：wrapped 结果如实落进 Job 生命周期——绿闸 → evaluated→ranked
→applied→closed 且 apply 证据就是 wrapped 通路里 ``gate_change()`` 产出的
那份报告；红闸 → candidate 记 failed（不静默丢弃）→ evaluated→closed。
"""
import ast
from datetime import datetime
from pathlib import Path

import pytest

from thor.engine.contracts import (CandidateAction, ContractError, EvalCase,
                                  EvalSuite, ExpectedEffect, Expr, Playbook,
                                  Snapshot, Trigger)
from thor.engine.eval import scoring as scoring_registry
from thor.engine.eval.change_gate import ChangeType
from thor.engine.eval.runner import DecisionRecord
from thor.engine.rsi.guard import (ProtectedResource, RSIChangeKind,
                                  RSIPermissionError, RSIProposal)
from thor.engine.rsi.levels import SelfImproveLevel
from thor.engine.rsi.optimization_adapters import (PROMPT_VARIANT_JOB_KIND,
                                                  THRESHOLD_JOB_KIND,
                                                  run_prompt_variant_job,
                                                  run_threshold_job)
from thor.engine.rsi.optimization_job import (HumanConfirmation, JobStatus,
                                             SearchSpace)
from thor.engine.rsi.pacing import (DeploymentRecord, PacingContext,
                                   PacingPolicy)
from thor.engine.rsi.text_path import PromptVariant


def _pacing() -> PacingContext:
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
        "alpha.opt.scoring", lambda case, d: {"self_consistency": 1.0,
                                              "action_efficiency": 1.0})
    assertion = "value <= 1" if passing else "value >= 999"
    case = EvalCase(
        id="alpha.opt.case.one", domain="alpha",
        input_snapshot=Snapshot(signals={}, memory_hits=(),
                                objective_id="alpha.obj",
                                available_tools=("alpha.thing.adjust",),
                                playbook_id="alpha.play.one",
                                playbook_version=1, clock="2026-01-01"),
        assertions=(Expr.compile(assertion),),
        scoring="alpha.opt.scoring", n_repeats=1)
    return EvalSuite(id="alpha.opt.suite", cases=(case,), baseline_score=0.5,
                     held_out_ratio=0.0)


async def _decider(snapshot):
    return DecisionRecord(action="alpha.thing.adjust", variables={"value": 0})


def _la_proposal(level=SelfImproveLevel.L_A.value,
                 kind=RSIChangeKind.TIGHTEN, resource=None) -> RSIProposal:
    return RSIProposal(level=level, resource=resource, change_kind=kind,
                       description="raise trigger threshold")


def _rebuild(value: float, version: int) -> Playbook:
    return _playbook(threshold=value, version=version)


def _lb_proposal(resource=None) -> RSIProposal:
    return RSIProposal(level=SelfImproveLevel.L_B.value, resource=resource,
                       change_kind=RSIChangeKind.NEUTRAL,
                       description="soften cart wording")


def _variant() -> PromptVariant:
    return PromptVariant(prompt_id="alpha.prompt.one", version=2,
                         parent_version=1, text="be extra gentle about it")


def _confirmation() -> HumanConfirmation:
    return HumanConfirmation(confirmed_by="ops@example.com",
                             confirmed_at="2026-08-17T10:00:00+00:00",
                             actor_role="tenant_admin")


# ---------------------------------------------------------------- L-A 迁入


async def test_threshold_job_green_gate_behaves_like_direct_apply():
    job, result = await run_threshold_job(
        job_id="job-la-1", proposal=_la_proposal(),
        old_playbook=_playbook(), old_value=0.3, new_value=0.35,
        tighter_direction="up", rebuild=_rebuild,
        eval_suite=_suite(), decider=_decider, pacing=_pacing())

    # wrapped 语义原样保留（对齐 test_applies_tighten_with_green_gate）
    assert result.applied
    assert result.new_playbook.version == 2
    assert "0.35" in result.new_playbook.trigger.condition.source
    assert result.old_playbook.version == 1

    # Job 生命周期走完：applied 证据 = gate_change 产出的那份报告
    assert job.kind == THRESHOLD_JOB_KIND
    assert job.status is JobStatus.CLOSED
    [(ranked_candidate, evaluation)] = job.ranking
    assert ranked_candidate.params == {"threshold": 0.35}
    assert evaluation.score == 1.0
    record = job.applied_record(ranked_candidate.candidate_id)
    assert record is not None
    assert record.gate_report is result.gate_report
    assert record.gate_report.approved is True
    assert record.gate_report.descriptor.change_type is ChangeType.PLAYBOOK


async def test_threshold_job_red_gate_records_failed_candidate():
    job, result = await run_threshold_job(
        job_id="job-la-2", proposal=_la_proposal(),
        old_playbook=_playbook(), old_value=0.3, new_value=0.35,
        tighter_direction="up", rebuild=_rebuild,
        eval_suite=_suite(passing=False), decider=_decider, pacing=_pacing())

    assert not result.applied
    assert result.reason == "eval_gate_failed"
    assert result.new_playbook is None

    # 不静默丢弃：failed 记录在案，Job 走 evaluated→closed 收尾
    assert job.status is JobStatus.CLOSED
    [candidate] = job.candidates
    assert job.failure_of(candidate.candidate_id) == "eval_gate_failed"
    assert job.applied_record(candidate.candidate_id) is None
    assert job.ranking is None


async def test_threshold_job_lx_protected_resource_still_raises():
    with pytest.raises(RSIPermissionError, match="protected resource"):
        await run_threshold_job(
            job_id="job-la-3",
            proposal=_la_proposal(resource=ProtectedResource.EVAL_GATE_THRESHOLD),
            old_playbook=_playbook(), old_value=0.3, new_value=0.35,
            tighter_direction="up", rebuild=_rebuild,
            eval_suite=_suite(), decider=_decider, pacing=_pacing())


async def test_threshold_job_pacing_violation_still_raises():
    playbook = _playbook()
    ctx = PacingContext(
        policy=PacingPolicy(weekly_cap=10), now=datetime(2026, 1, 1),
        env="sim", history=(
            DeploymentRecord(playbook_id=playbook.id, env="sim",
                             deployed_at=datetime(2026, 1, 1)),))
    with pytest.raises(RSIPermissionError):
        await run_threshold_job(
            job_id="job-la-4", proposal=_la_proposal(),
            old_playbook=playbook, old_value=0.3, new_value=0.35,
            tighter_direction="up", rebuild=_rebuild,
            eval_suite=_suite(), decider=_decider, pacing=ctx)


async def test_threshold_job_out_of_space_candidate_fails_before_any_gate():
    # SearchSpace 越界在构造期炸——wrapped 通路（含 eval）根本不该被跑到
    narrow = SearchSpace(bounds={"threshold": (0.0, 0.32)})
    with pytest.raises(ContractError, match="out of bounds"):
        await run_threshold_job(
            job_id="job-la-5", proposal=_la_proposal(),
            old_playbook=_playbook(), old_value=0.3, new_value=0.35,
            tighter_direction="up", rebuild=_rebuild,
            eval_suite=_suite(), decider=_decider, pacing=_pacing(),
            search_space=narrow)


async def test_threshold_job_experiment_id_reaches_candidate():
    job, _ = await run_threshold_job(
        job_id="job-la-6", proposal=_la_proposal(),
        old_playbook=_playbook(), old_value=0.3, new_value=0.35,
        tighter_direction="up", rebuild=_rebuild,
        eval_suite=_suite(), decider=_decider, pacing=_pacing(),
        experiment_id="exp-42")
    [candidate] = job.candidates
    assert candidate.experiment_id == "exp-42"


# ---------------------------------------------------------------- L-B 迁入


async def test_prompt_variant_job_green_gate_with_confirmation():
    job, result = await run_prompt_variant_job(
        job_id="job-lb-1", variant=_variant(), proposal=_lb_proposal(),
        suite=_suite(), decider=_decider, pacing=_pacing(),
        playbook=_playbook(), confirmation=_confirmation())

    # wrapped 语义原样保留（对齐 test_happy_path_applies_with_correct_...）
    assert result.applied is True
    assert result.rollback_to_version == 1
    assert result.variant.version == 2

    assert job.kind == PROMPT_VARIANT_JOB_KIND
    assert job.status is JobStatus.CLOSED
    [(candidate, _)] = job.ranking
    record = job.applied_record(candidate.candidate_id)
    assert record is not None
    assert record.gate_report is result.gate_report
    # 审计三要素完整——裸布尔在 Job 层已不存在
    assert record.confirmation.confirmed_by == "ops@example.com"
    assert record.confirmation.confirmed_at == "2026-08-17T10:00:00+00:00"
    assert record.confirmation.actor_role == "tenant_admin"


async def test_prompt_variant_job_without_confirmation_raises():
    # 行为不变：human_confirmed 缺失由 wrapped 通路抛 RSIPermissionError
    with pytest.raises(RSIPermissionError, match="human"):
        await run_prompt_variant_job(
            job_id="job-lb-2", variant=_variant(), proposal=_lb_proposal(),
            suite=_suite(), decider=_decider, pacing=_pacing(),
            playbook=_playbook(), confirmation=None)


async def test_prompt_variant_job_red_gate_records_failed_candidate():
    job, result = await run_prompt_variant_job(
        job_id="job-lb-3", variant=_variant(), proposal=_lb_proposal(),
        suite=_suite(passing=False), decider=_decider, pacing=_pacing(),
        playbook=_playbook(), confirmation=_confirmation())

    assert result.applied is False
    assert result.reason == "eval_gate_failed"
    assert job.status is JobStatus.CLOSED
    [candidate] = job.candidates
    assert job.failure_of(candidate.candidate_id) == "eval_gate_failed"
    assert job.ranking is None


async def test_prompt_variant_job_lx_protected_resource_still_raises():
    with pytest.raises(RSIPermissionError, match="protected resource"):
        await run_prompt_variant_job(
            job_id="job-lb-4", variant=_variant(),
            proposal=_lb_proposal(
                resource=ProtectedResource.EVAL_GATE_THRESHOLD),
            suite=_suite(), decider=_decider, pacing=_pacing(),
            playbook=_playbook(), confirmation=_confirmation())


# ---------------------------------------------------------------- 引擎纯度


@pytest.mark.parametrize("module_path", [
    "rsi/optimization_job.py",
    "rsi/optimization_adapters.py",
])
def test_engine_modules_do_not_import_packs(module_path):
    src = (Path(__file__).resolve().parents[2] / "engine" / module_path).read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("thor.packs"), alias.name
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            assert not module.startswith("thor.packs"), module
