"""optimization_jobs / optimization_candidates 两表 + persist_job 落库
（3C0-1，迁移 0124）。

任务书 Tests First 清单的落库半边：

- human_confirmed 审计字段落库断言——谁（human_confirmed_by）/何时
  （human_confirmed_at）/什么身份（human_confirmed_role）三要素逐列可查，
  同时完整 EvidenceRecord 形态的 payload 落 ``apply_audit`` JSON（转-4：
  裸布尔无留痕的修复）；
- experiment_id 可空钩子（3D）：有值落值、没值落 NULL，空串在契约层已拦；
- failed candidate 落 status="failed" + failure_reason，不静默丢弃；
- persist_job 幂等：同一 Job 重复持久化不复制行。

表归属 PLATFORM（app.infra.db_bindings），与 rsi_deployment_records /
reward_records 同性质：引擎/平台级治理概念，不属于任何单一业务域。
"""
from datetime import datetime

from sqlalchemy import func, select

from thor.domain.optimization_models import (OptimizationCandidateRecord,
                                            OptimizationJobRecord)
from thor.engine.contracts import (CandidateAction, EvalCase, EvalSuite,
                                  ExpectedEffect, Expr, Playbook, Snapshot,
                                  Trigger)
from thor.engine.eval import scoring as scoring_registry
from thor.engine.eval.runner import DecisionRecord
from thor.engine.rsi.guard import RSIChangeKind, RSIProposal
from thor.engine.rsi.levels import SelfImproveLevel
from thor.engine.rsi.optimization_adapters import (run_prompt_variant_job,
                                                  run_threshold_job)
from thor.engine.rsi.optimization_job import HumanConfirmation, JobStatus
from thor.engine.rsi.pacing import PacingContext, PacingPolicy
from thor.engine.rsi.text_path import PromptVariant
from thor.governance.optimization_repo import persist_job

TENANT = "tenant-3c0"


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
        "alpha.optdb.scoring", lambda case, d: {"self_consistency": 1.0,
                                                "action_efficiency": 1.0})
    assertion = "value <= 1" if passing else "value >= 999"
    case = EvalCase(
        id="alpha.optdb.case.one", domain="alpha",
        input_snapshot=Snapshot(signals={}, memory_hits=(),
                                objective_id="alpha.obj",
                                available_tools=("alpha.thing.adjust",),
                                playbook_id="alpha.play.one",
                                playbook_version=1, clock="2026-01-01"),
        assertions=(Expr.compile(assertion),),
        scoring="alpha.optdb.scoring", n_repeats=1)
    return EvalSuite(id="alpha.optdb.suite", cases=(case,),
                     baseline_score=0.5, held_out_ratio=0.0)


async def _decider(snapshot):
    return DecisionRecord(action="alpha.thing.adjust", variables={"value": 0})


def _confirmation() -> HumanConfirmation:
    return HumanConfirmation(confirmed_by="ops@example.com",
                             confirmed_at="2026-08-17T10:00:00+00:00",
                             actor_role="tenant_admin")


async def _green_lb_job(job_id: str = "job-db-lb",
                        experiment_id: str | None = "exp-7"):
    job, result = await run_prompt_variant_job(
        job_id=job_id,
        variant=PromptVariant(prompt_id="alpha.prompt.one", version=2,
                              parent_version=1, text="gentle wording"),
        proposal=RSIProposal(level=SelfImproveLevel.L_B.value,
                             change_kind=RSIChangeKind.NEUTRAL,
                             description="soften cart wording"),
        suite=_suite(), decider=_decider, pacing=_pacing(),
        playbook=_playbook(), confirmation=_confirmation(),
        experiment_id=experiment_id)
    assert result.applied and job.status is JobStatus.CLOSED
    return job


# ------------------------------------------------- 审计三要素落库（转-4）


async def test_human_confirmed_audit_triple_lands_in_columns(db_session):
    job = await _green_lb_job()
    await persist_job(db_session, job, tenant_id=TENANT)

    row = (await db_session.scalars(
        select(OptimizationCandidateRecord).where(
            OptimizationCandidateRecord.job_id == "job-db-lb"))).one()

    # 谁 / 何时 / 什么身份——三要素逐列断言
    assert row.human_confirmed_by == "ops@example.com"
    assert row.human_confirmed_at == "2026-08-17T10:00:00+00:00"
    assert row.human_confirmed_role == "tenant_admin"

    # 完整留痕 payload：确认三要素 + gate 结论，EvidenceRecord 形态
    assert row.applied is True
    assert row.apply_audit["human_confirmation"]["confirmed_by"] \
        == "ops@example.com"
    assert row.apply_audit["gate"]["approved"] is True
    assert row.apply_audit["gate"]["reason"] == "approved"
    assert row.apply_audit["gate"]["change_type"] == "prompt"
    assert row.apply_audit["gate"]["target"] == "alpha.prompt.one"

    # 往返可重建：留痕不是只写不读的日志
    rebuilt = HumanConfirmation.from_dict(
        row.apply_audit["human_confirmation"])
    assert rebuilt == _confirmation()


async def test_job_row_lands_with_status_and_search_space(db_session):
    job = await _green_lb_job(job_id="job-db-lb2")
    await persist_job(db_session, job, tenant_id=TENANT)

    row = await db_session.get(OptimizationJobRecord, "job-db-lb2")
    assert row is not None
    assert row.tenant_id == TENANT
    assert row.status == "closed"
    assert row.kind == "l_b_prompt_variant"
    assert row.objective_metric == "eval_pass_rate"
    assert row.objective_direction == "maximize"
    assert row.search_space["choices"]["prompt_version"] == ["2"]


# ------------------------------------------------- experiment_id 可空钩子（3D）


async def test_experiment_id_column_nullable_and_value_preserved(db_session):
    with_exp = await _green_lb_job(job_id="job-db-exp", experiment_id="exp-7")
    without_exp = await _green_lb_job(job_id="job-db-noexp",
                                      experiment_id=None)
    await persist_job(db_session, with_exp, tenant_id=TENANT)
    await persist_job(db_session, without_exp, tenant_id=TENANT)

    row_with = (await db_session.scalars(
        select(OptimizationCandidateRecord).where(
            OptimizationCandidateRecord.job_id == "job-db-exp"))).one()
    row_without = (await db_session.scalars(
        select(OptimizationCandidateRecord).where(
            OptimizationCandidateRecord.job_id == "job-db-noexp"))).one()
    assert row_with.experiment_id == "exp-7"
    assert row_without.experiment_id is None


# ------------------------------------------------- failed 落库不静默丢弃


async def test_failed_candidate_lands_with_reason(db_session):
    job, result = await run_threshold_job(
        job_id="job-db-red",
        proposal=RSIProposal(level=SelfImproveLevel.L_A.value,
                             change_kind=RSIChangeKind.TIGHTEN,
                             description="raise trigger threshold"),
        old_playbook=_playbook(), old_value=0.3, new_value=0.35,
        tighter_direction="up",
        rebuild=lambda v, ver: _playbook(threshold=v, version=ver),
        eval_suite=_suite(passing=False), decider=_decider,
        pacing=_pacing())
    assert not result.applied
    await persist_job(db_session, job, tenant_id=TENANT)

    row = (await db_session.scalars(
        select(OptimizationCandidateRecord).where(
            OptimizationCandidateRecord.job_id == "job-db-red"))).one()
    assert row.status == "failed"
    assert row.failure_reason == "eval_gate_failed"
    assert row.applied is False
    assert row.rank is None
    assert row.human_confirmed_by == ""
    assert row.apply_audit is None


# ------------------------------------------------- 幂等：重复持久化不复制行


async def test_persist_job_is_idempotent(db_session):
    job = await _green_lb_job(job_id="job-db-idem")
    await persist_job(db_session, job, tenant_id=TENANT)
    await persist_job(db_session, job, tenant_id=TENANT)

    job_count = (await db_session.execute(
        select(func.count()).select_from(OptimizationJobRecord).where(
            OptimizationJobRecord.id == "job-db-idem"))).scalar_one()
    cand_count = (await db_session.execute(
        select(func.count()).select_from(OptimizationCandidateRecord).where(
            OptimizationCandidateRecord.job_id == "job-db-idem"))).scalar_one()
    assert job_count == 1
    assert cand_count == 1


# ------------------------------------------------- 表归属登记


def test_tables_registered_in_platform_db():
    from thor_platform import db_bindings as bind
    assert bind.TABLE_DB["optimization_jobs"] == bind.PLATFORM
    assert bind.TABLE_DB["optimization_candidates"] == bind.PLATFORM
