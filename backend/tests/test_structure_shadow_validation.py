"""agent/intelligence/structure_shadow.py：L-C shadow 验证例全链（三期批次
3C2-2，docs/phase3/batch3C-plan.md §4）。

假数据端口（假证据源/假 Critic/假 shadow runner）+ 真 sqlite 会话，覆盖：

- 人审拒绝 → 拒绝原因回流 Preference 池（3B3 preference_pairs），幂等；
- 人审批准 + gate 判红 → 版本行已写、gate 原因回流 Preference 池；
- 全链走通：人审→version+1（3A0-4 playbook_versions）→gate→shadow，
  终局 stage = ROLLOUT_STAGES 的 prod_shadow，不自动推进 canary；
- ``HumanReviewDecision`` 两态互斥的构造期校验（转-4 裸布尔拒收）。
"""
import ast
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import func, select

# 顶层显式导入——保证 Base.metadata 在 conftest.db_engine 的 create_all
# 跑之前已收到 preference_pairs / playbook_versions 表定义（与
# test_preference_pool.py 同一写法）。
from app.domain.preference_models import PreferencePair  # noqa: F401
from app.domain.version_models import PlaybookVersion  # noqa: F401
from agent.engine.contracts import (CandidateAction, ContractError, EvalCase,
                                  EvalSuite, Expr, ExpectedEffect, Playbook,
                                  Snapshot, Trigger)
from agent.engine.eval import scoring as scoring_registry
from agent.engine.eval.runner import DecisionRecord
from agent.engine.harness.evidence import CriticObjection
from agent.engine.loop.critic import CriticVerdict
from agent.engine.rsi.guard import RSIProposal
from agent.engine.rsi.levels import ROLLOUT_STAGES, SelfImproveLevel
from agent.engine.rsi.optimization_job import HumanConfirmation, JobStatus
from agent.engine.rsi.pacing import PacingContext, PacingPolicy
from agent.engine.rsi.structure_optimizer import (FailureClusterEvidence,
                                                OutcomeStatsEvidence,
                                                propose_structure_change)
from agent.engine.rsi.structure_path import PlaybookStructureChange
from agent.intelligence.preference.ingest import rejection_pair_key
from agent.intelligence.structure_shadow import (STAGE_PROD_SHADOW,
                                               STAGE_REJECTED_GATE,
                                               STAGE_REJECTED_HUMAN,
                                               HumanReviewDecision,
                                               ShadowRunReport,
                                               StructureShadowResult,
                                               playbook_definition,
                                               run_structure_shadow_validation)

pytestmark = pytest.mark.asyncio

TENANT = "tenant-structure-shadow"


# ---------------------------------------------------------------- 共享假件

def _pacing() -> PacingContext:
    return PacingContext(policy=PacingPolicy(weekly_cap=10),
                         now=datetime(2026, 1, 1), env="sim")


def _action(tool: str = "alpha.thing.adjust") -> CandidateAction:
    return CandidateAction(tool=tool, version=1, param_space={})


def _playbook(version: int = 1, actions=None) -> Playbook:
    return Playbook(
        id="alpha.play.one", version=version, domain="alpha",
        trigger=Trigger.of("alpha.metric.rate", "rate >= 0.3"),
        activation_lag="0s", observation_window="7d", attribution="holdout",
        candidate_actions=actions or (_action(),),
        expected_effect=ExpectedEffect(signal="alpha.metric.gain",
                                       direction="up", min_delta=1.0))


def _suite(passing: bool = True) -> EvalSuite:
    scoring_registry.register(
        "alpha.shadowchain.scoring",
        lambda case, d: {"self_consistency": 1.0, "action_efficiency": 1.0})
    assertion = "value <= 1" if passing else "value >= 999"
    case = EvalCase(
        id="alpha.shadowchain.case.one", domain="alpha",
        input_snapshot=Snapshot(signals={}, memory_hits=(),
                                objective_id="alpha.obj",
                                available_tools=("alpha.thing.adjust",
                                                 "alpha.thing.notify"),
                                playbook_id="alpha.play.one",
                                playbook_version=1, clock="2026-01-01"),
        assertions=(Expr.compile(assertion),),
        scoring="alpha.shadowchain.scoring", n_repeats=1)
    return EvalSuite(id="alpha.shadowchain.suite", cases=(case,),
                     baseline_score=0.5, held_out_ratio=0.0)


async def _decider(snapshot):
    return DecisionRecord(action="alpha.thing.adjust",
                          variables={"value": 0})


def _change() -> PlaybookStructureChange:
    old = _playbook(version=1, actions=(_action("alpha.thing.adjust"),))
    new = _playbook(version=2,
                    actions=(_action("alpha.thing.adjust"),
                             _action("alpha.thing.notify")))
    return PlaybookStructureChange(old_playbook=old, new_playbook=new)


class _ClusterSource:
    async def clusters_for_target(self, target: str):
        return (FailureClusterEvidence(
            cluster_signature="timeout#prompt=#model=#playbook=x@1#tool=t",
            count=5, failure_class="tool_failure", summary="timeout"),)


class _StatsSource:
    async def stats_for_target(self, target: str):
        return (OutcomeStatsEvidence(
            stats_key=f"{target}:primary", target=target, window="primary",
            hits=2, misses=8),)


async def _critic(prompt):
    return CriticVerdict(objection=CriticObjection(
        reason="the extra notify step may spam operators", confidence=0.6))


class _ShadowRunner:
    def __init__(self, ok: bool = True):
        self.ok = ok
        self.seen: list = []

    async def run_shadow(self, change):
        self.seen.append(change)
        return ShadowRunReport(ok=self.ok, detail="shadow run finished")


def _confirmation() -> HumanConfirmation:
    return HumanConfirmation(confirmed_by="reviewer-9",
                             confirmed_at="2026-01-01T08:00:00",
                             actor_role="ops_admin")


async def _proposal():
    return await propose_structure_change(
        change=_change(), failure_source=_ClusterSource(),
        outcome_source=_StatsSource(), critic_caller=_critic,
        guard_proposal=RSIProposal(level=SelfImproveLevel.L_C.value,
                                   description="add notify step"))


async def _run(db_session, *, review, passing=True, runner=None,
               job_id="shadow-job-1") -> StructureShadowResult:
    proposal = await _proposal()
    return await run_structure_shadow_validation(
        db_session, tenant_id=TENANT, proposal=proposal, review=review,
        job_id=job_id, suite=_suite(passing=passing), decider=_decider,
        pacing=_pacing(), shadow_runner=runner or _ShadowRunner())


async def _pair_rows(db_session):
    rows = (await db_session.execute(select(PreferencePair))).scalars().all()
    return rows


# ---------------------------------------------------- HumanReviewDecision


def test_approval_requires_human_confirmation_value_object():
    with pytest.raises(ContractError, match="HumanConfirmation"):
        HumanReviewDecision(approved=True, confirmation=None)
    with pytest.raises(ContractError, match="HumanConfirmation"):
        HumanReviewDecision(approved=True, confirmation=True)  # 裸布尔拒收


def test_rejection_requires_a_reason_and_no_confirmation():
    with pytest.raises(ContractError, match="reason"):
        HumanReviewDecision(approved=False)
    with pytest.raises(ContractError, match="mutually exclusive"):
        HumanReviewDecision(approved=False, rejection_reason="too risky",
                            confirmation=_confirmation())


def test_approval_must_not_carry_a_rejection_reason():
    with pytest.raises(ContractError, match="mutually exclusive"):
        HumanReviewDecision(approved=True, confirmation=_confirmation(),
                            rejection_reason="huh")


# ---------------------------------------------------- 人审拒绝 → 回流


async def test_human_rejection_flows_back_to_preference_pool(db_session):
    review = HumanReviewDecision(
        approved=False,
        rejection_reason="notify step would page the on-call at night")
    result = await _run(db_session, review=review)

    assert result.stage == STAGE_REJECTED_HUMAN
    assert result.version_row is None
    assert result.job is None
    assert result.shadow is None

    pair = result.preference_pair
    assert pair is not None
    assert pair.tenant_id == TENANT
    assert pair.status == "rejected_only"
    assert pair.pair_key == rejection_pair_key(
        "lc_structure:alpha.play.one:v2")
    snapshot = pair.rejected_snapshot
    assert snapshot["rejected_reason"] == review.rejection_reason
    assert "alpha.thing.notify" in snapshot["diff"]
    assert snapshot["failure_clusters"]
    assert snapshot["objection"] is not None

    # 版本表不应有任何写入
    n_versions = (await db_session.execute(
        select(func.count()).select_from(PlaybookVersion))).scalar_one()
    assert n_versions == 0


async def test_repeated_rejection_is_idempotent(db_session):
    review = HumanReviewDecision(approved=False,
                                 rejection_reason="still too noisy")
    await _run(db_session, review=review)
    await _run(db_session, review=review)
    rows = await _pair_rows(db_session)
    assert len(rows) == 1  # 同一提案重复驳回落回同一行


# ---------------------------------------------------- gate 判红 → 回流


async def test_gate_rejection_writes_version_and_flows_back(db_session):
    review = HumanReviewDecision(approved=True, confirmation=_confirmation())
    result = await _run(db_session, review=review, passing=False)

    assert result.stage == STAGE_REJECTED_GATE
    assert result.apply_result.applied is False
    assert result.apply_result.reason == "eval_gate_failed"
    assert result.shadow is None

    # 人审→version+1 先于 gate：版本行已写且如实留存
    assert result.version_row is not None
    assert result.version_row.version == 2
    assert result.version_row.created_by == "reviewer-9"
    row = (await db_session.execute(select(PlaybookVersion).where(
        PlaybookVersion.entity_id == "alpha.play.one",
        PlaybookVersion.version == 2))).scalar_one()
    assert row.content_snapshot["candidate_actions"][1]["tool"] \
        == "alpha.thing.notify"

    # gate 原因回流 Preference 池
    pair = result.preference_pair
    assert pair is not None
    assert pair.rejected_snapshot["rejected_reason"] \
        == "gate_rejected:eval_gate_failed"

    # Job 红收尾：failed 记录在案，不静默丢弃
    assert result.job.status is JobStatus.CLOSED
    assert result.job.failure_of("alpha.play.one:v2") == "eval_gate_failed"


# ---------------------------------------------------- 全链走通 → shadow


async def test_full_chain_reaches_prod_shadow(db_session):
    runner = _ShadowRunner(ok=True)
    review = HumanReviewDecision(approved=True, confirmation=_confirmation())
    result = await _run(db_session, review=review, runner=runner)

    # 终局 = ROLLOUT_STAGES 第二级，不自定义字符串、不自动推进 canary
    assert result.stage == STAGE_PROD_SHADOW == ROLLOUT_STAGES[1]

    # version+1 落库
    row = (await db_session.execute(select(PlaybookVersion).where(
        PlaybookVersion.entity_id == "alpha.play.one",
        PlaybookVersion.version == 2))).scalar_one()
    assert row.tenant_id == TENANT
    assert row.change_reason.startswith("L-C structure change v1->v2")

    # gate 绿 + Job 生命周期收口 + 人点确认留痕
    assert result.apply_result.applied is True
    assert result.job.status is JobStatus.CLOSED
    record = result.job.applied_record("alpha.play.one:v2")
    assert record is not None
    assert record.confirmation.confirmed_by == "reviewer-9"
    assert record.gate_report.approved is True

    # shadow 真的被叫到，且拿到的是这次结构改动
    assert result.shadow == ShadowRunReport(ok=True,
                                            detail="shadow run finished")
    assert len(runner.seen) == 1
    assert runner.seen[0].new_playbook.version == 2

    # 全链走通不产生 preference 回流
    assert result.preference_pair is None
    assert await _pair_rows(db_session) == []


async def test_failed_shadow_report_is_kept_not_raised(db_session):
    """shadow 报告 ok=False 原样保留在结果里——交给人/后续任务判断，
    不升级成异常、不静默丢弃。"""
    runner = _ShadowRunner(ok=False)
    review = HumanReviewDecision(approved=True, confirmation=_confirmation())
    result = await _run(db_session, review=review, runner=runner)
    assert result.stage == STAGE_PROD_SHADOW
    assert result.shadow.ok is False


# ---------------------------------------------------- 定义序列化


def test_playbook_definition_is_json_shaped():
    definition = playbook_definition(_playbook(version=2, actions=(
        _action("alpha.thing.adjust"), _action("alpha.thing.notify"))))
    assert definition["id"] == "alpha.play.one"
    assert definition["version"] == 2
    assert definition["trigger"]["condition"] == "rate >= 0.3"
    assert [a["tool"] for a in definition["candidate_actions"]] \
        == ["alpha.thing.adjust", "alpha.thing.notify"]
    assert definition["expected_effect"]["min_delta"] == 1.0


# ---------------------------------------------------- 边界：不碰执行引擎


def test_module_does_not_import_execution_or_packs():
    src = (Path(__file__).resolve().parents[2]
           / "agent/intelligence/structure_shadow.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    banned = ("agent.execution", "app.packs")
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith(banned), alias.name
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            assert not module.startswith(banned), module
