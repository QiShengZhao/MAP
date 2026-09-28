"""engine/rsi/structure_optimizer.py：L-C 结构级窄通路迁入统一 Job +
真实证据源端口（三期批次 3C2-1，docs/phase3/batch3C-plan.md §4）。

§47 要点的测试落点：

- 无证据提案**构造期拒绝**（直接构造 + 经生成器两条路径都拒）；
- 提案针对 L-X 受保护对象 → ``assert_rsi_may_apply`` 拦截（既有闸，加用例）；
- 人审强制回归（L_C 在 ``REQUIRES_HUMAN_REVIEW``，复用不改）；
- 提案带反对理由（Critic 反向论证，Goodhart 防护第 3 条）——含 Critic
  不可用时「不可用 ≠ 无异议」的降级语义；
- Job 生命周期与 ``optimization_adapters`` 迁入先例同形状（绿：rank+apply；
  红：failed 收尾，不静默丢弃）。

与 ``test_rsi_structure_path.py`` 同构造方式：域无关的假剧本/假 decider/
假证据源，不涉及任何真实业务语义。
"""
import ast
from datetime import datetime
from pathlib import Path

import pytest

from thor.engine.contracts import (CandidateAction, ContractError, EvalCase,
                                  EvalSuite, Expr, ExpectedEffect, Playbook,
                                  Snapshot, Trigger)
from thor.engine.eval import scoring as scoring_registry
from thor.engine.eval.runner import DecisionRecord
from thor.engine.harness.evidence import CriticObjection
from thor.engine.loop.critic import CriticVerdict
from thor.engine.rsi.guard import (ProtectedResource, RSIChangeKind,
                                  RSIPermissionError, RSIProposal)
from thor.engine.rsi.levels import REQUIRES_HUMAN_REVIEW, SelfImproveLevel
from thor.engine.rsi.optimization_job import HumanConfirmation, JobStatus
from thor.engine.rsi.pacing import PacingContext, PacingPolicy
from thor.engine.rsi.structure_optimizer import (STRUCTURE_JOB_KIND,
                                                FailureClusterEvidence,
                                                OutcomeStatsEvidence,
                                                StructureProposal,
                                                propose_structure_change,
                                                run_structure_job)
from thor.engine.rsi.structure_path import PlaybookStructureChange

pytestmark = pytest.mark.asyncio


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
        "alpha.structopt.scoring",
        lambda case, d: {"self_consistency": 1.0, "action_efficiency": 1.0})
    assertion = "value <= 1" if passing else "value >= 999"
    case = EvalCase(
        id="alpha.structopt.case.one", domain="alpha",
        input_snapshot=Snapshot(signals={}, memory_hits=(),
                                objective_id="alpha.obj",
                                available_tools=("alpha.thing.adjust",
                                                 "alpha.thing.notify"),
                                playbook_id="alpha.play.one",
                                playbook_version=1, clock="2026-01-01"),
        assertions=(Expr.compile(assertion),),
        scoring="alpha.structopt.scoring", n_repeats=1)
    return EvalSuite(id="alpha.structopt.suite", cases=(case,),
                     baseline_score=0.5, held_out_ratio=0.0)


def _counting_decider(value: int = 0):
    calls = {"n": 0}

    async def _d(snapshot):
        calls["n"] += 1
        return DecisionRecord(action="alpha.thing.adjust",
                              variables={"value": value})

    return _d, calls


def _change() -> PlaybookStructureChange:
    old = _playbook(version=1, actions=(_action("alpha.thing.adjust"),))
    new = _playbook(version=2,
                    actions=(_action("alpha.thing.adjust"),
                             _action("alpha.thing.notify")))
    return PlaybookStructureChange(old_playbook=old, new_playbook=new)


def _cluster_evidence() -> FailureClusterEvidence:
    return FailureClusterEvidence(
        cluster_signature="timeout calling tool#prompt=p1#model=m1"
                          "#playbook=alpha.play.one@1#tool=t1",
        count=7, failure_class="tool_failure",
        summary="timeout calling tool")


def _stats_evidence() -> OutcomeStatsEvidence:
    return OutcomeStatsEvidence(
        stats_key="alpha.play.one:primary", target="alpha.play.one",
        window="primary", hits=3, misses=9)


class _ClusterSource:
    def __init__(self, items=()):
        self._items = tuple(items)
        self.asked_for: list[str] = []

    async def clusters_for_target(self, target: str):
        self.asked_for.append(target)
        return self._items


class _StatsSource:
    def __init__(self, items=()):
        self._items = tuple(items)

    async def stats_for_target(self, target: str):
        return self._items


def _objecting_critic(reason: str = "removing the notify step hides "
                                    "failures instead of fixing them",
                      confidence: float = 0.8):
    async def _caller(prompt):
        return CriticVerdict(
            objection=CriticObjection(reason=reason, confidence=confidence))
    return _caller


def _no_objection_critic():
    async def _caller(prompt):
        return CriticVerdict(objection=None, available=True)
    return _caller


def _guard(resource=None, kind=RSIChangeKind.NEUTRAL) -> RSIProposal:
    return RSIProposal(level=SelfImproveLevel.L_C.value, resource=resource,
                       change_kind=kind, description="reshape playbook steps")


def _confirmation() -> HumanConfirmation:
    return HumanConfirmation(confirmed_by="reviewer-1",
                             confirmed_at="2026-01-01T00:00:00",
                             actor_role="ops_admin")


async def _proposal(*, clusters=None, stats=None, critic=None,
                    guard=None) -> StructureProposal:
    return await propose_structure_change(
        change=_change(),
        failure_source=_ClusterSource(
            clusters if clusters is not None else (_cluster_evidence(),)),
        outcome_source=_StatsSource(
            stats if stats is not None else (_stats_evidence(),)),
        critic_caller=critic or _objecting_critic(),
        guard_proposal=guard or _guard())


# ------------------------------------------------------- 证据值对象构造期校验


def test_cluster_evidence_requires_signature_and_count():
    with pytest.raises(ContractError, match="signature"):
        FailureClusterEvidence(cluster_signature="", count=1,
                               failure_class="tool_failure")
    with pytest.raises(ContractError, match="count"):
        FailureClusterEvidence(cluster_signature="sig", count=0,
                               failure_class="tool_failure")


def test_stats_evidence_requires_at_least_one_settled_sample():
    """hit+miss 都是 0 的「统计」什么也没观测到，不构成证据。"""
    with pytest.raises(ContractError, match="sample"):
        OutcomeStatsEvidence(stats_key="k", target="alpha.play.one",
                             window="primary", hits=0, misses=0)


# ------------------------------------------------------- 无证据提案构造期拒绝


async def test_no_evidence_proposal_rejected_at_construction():
    """直接构造：不引用任何失败簇/结算统计的提案根本不允许存在。"""
    with pytest.raises(ContractError, match="evidence"):
        StructureProposal(
            change=_change(), guard_proposal=_guard(),
            failure_clusters=(), outcome_stats=(),
            critic=CriticVerdict(objection=None, available=True))


async def test_generator_rejects_when_both_sources_are_empty():
    with pytest.raises(ContractError, match="evidence"):
        await _proposal(clusters=(), stats=())


async def test_single_evidence_kind_is_sufficient():
    """两类证据源是「或」不是「与」——只有失败簇（或只有结算统计）也够。"""
    p1 = await _proposal(stats=())
    assert p1.failure_clusters and not p1.outcome_stats
    p2 = await _proposal(clusters=())
    assert p2.outcome_stats and not p2.failure_clusters


# ------------------------------------------------------- Critic 反向论证


async def test_proposal_carries_critic_objection():
    proposal = await _proposal()
    assert proposal.critic.available is True
    assert proposal.critic.objection is not None
    assert "notify step" in proposal.critic.objection.reason
    assert proposal.proposal_id == "lc_structure:alpha.play.one:v2"


async def test_critic_caller_failure_degrades_to_unavailable():
    """Critic 崩了 ≠ Critic 说 OK——降级成显式的不可用态，人审能看见。"""
    async def _broken(prompt):
        raise RuntimeError("model backend down")

    proposal = await _proposal(critic=_broken)
    assert proposal.critic.available is False
    assert proposal.critic.objection is None


def test_unavailable_critic_with_objection_is_a_contradiction():
    with pytest.raises(ContractError, match="unavailable"):
        StructureProposal(
            change=_change(), guard_proposal=_guard(),
            failure_clusters=(_cluster_evidence(),), outcome_stats=(),
            critic=CriticVerdict(
                objection=CriticObjection(reason="x", confidence=0.9),
                available=False))


def test_guard_proposal_level_must_be_l_c():
    with pytest.raises(ContractError, match="L-C"):
        StructureProposal(
            change=_change(),
            guard_proposal=RSIProposal(level=SelfImproveLevel.L_A.value),
            failure_clusters=(_cluster_evidence(),), outcome_stats=(),
            critic=CriticVerdict(objection=None, available=True))


# ------------------------------------------------- 纯参数改动指回 L-A（回归）


def test_pure_parameter_change_cannot_enter_the_proposal_path():
    old = _playbook(version=1, actions=(_action("alpha.thing.adjust"),))
    new = Playbook(
        id="alpha.play.one", version=2, domain="alpha",
        trigger=old.trigger, activation_lag="0s", observation_window="7d",
        attribution="holdout",
        candidate_actions=(_action("alpha.thing.adjust"),),
        expected_effect=ExpectedEffect(signal="alpha.metric.gain",
                                       direction="up", min_delta=5.0))
    with pytest.raises(ContractError, match="parameter-only"):
        PlaybookStructureChange(old_playbook=old, new_playbook=new)


# ------------------------------------------------------- L-X 闸（既有闸加用例）


async def test_protected_target_proposal_is_blocked_by_lx_guard():
    decider, calls = _counting_decider()
    proposal = await _proposal(
        guard=_guard(resource=ProtectedResource.GUARDRAILS))
    with pytest.raises(RSIPermissionError, match="protected resource"):
        await run_structure_job(
            job_id="job-lx", proposal=proposal, suite=_suite(),
            decider=decider, pacing=_pacing(), confirmation=_confirmation())
    assert calls["n"] == 0


async def test_loosen_proposal_is_blocked_by_lx_guard():
    decider, calls = _counting_decider()
    proposal = await _proposal(guard=_guard(kind=RSIChangeKind.LOOSEN))
    with pytest.raises(RSIPermissionError):
        await run_structure_job(
            job_id="job-loosen", proposal=proposal, suite=_suite(),
            decider=decider, pacing=_pacing(), confirmation=_confirmation())
    assert calls["n"] == 0


# ------------------------------------------------------- 人审强制（回归）


def test_l_c_is_still_in_requires_human_review():
    """levels.py 复用不改——这条回归断言防止本批次有人动了层级表。"""
    assert SelfImproveLevel.L_C in REQUIRES_HUMAN_REVIEW


async def test_structure_job_without_confirmation_raises():
    decider, calls = _counting_decider()
    proposal = await _proposal()
    with pytest.raises(RSIPermissionError, match="human"):
        await run_structure_job(
            job_id="job-nohuman", proposal=proposal, suite=_suite(),
            decider=decider, pacing=_pacing(), confirmation=None)
    assert calls["n"] == 0


async def test_bare_bool_confirmation_is_refused():
    """转-4 回归：裸布尔没有谁/何时/身份留痕，Job 层拒收。"""
    decider, _ = _counting_decider()
    proposal = await _proposal()
    with pytest.raises(ContractError, match="bare bool"):
        await run_structure_job(
            job_id="job-bool", proposal=proposal, suite=_suite(),
            decider=decider, pacing=_pacing(), confirmation=True)


# ------------------------------------------------------- Job 生命周期


async def test_happy_path_job_applies_with_evidence_in_payload():
    decider, calls = _counting_decider(value=0)
    proposal = await _proposal()
    job, result = await run_structure_job(
        job_id="job-green", proposal=proposal, suite=_suite(),
        decider=decider, pacing=_pacing(), confirmation=_confirmation())

    assert result.applied is True
    assert calls["n"] == 1
    assert job.kind == STRUCTURE_JOB_KIND
    assert job.status is JobStatus.CLOSED

    candidate_id = "alpha.play.one:v2"
    assert job.rank_of(candidate_id) == 1
    record = job.applied_record(candidate_id)
    assert record is not None
    assert record.gate_report is result.gate_report
    assert record.confirmation is not None
    assert record.confirmation.confirmed_by == "reviewer-1"

    payload = job.candidates[0].payload
    assert _cluster_evidence().cluster_signature in payload["failure_clusters"]
    assert _stats_evidence().stats_key in payload["outcome_stats"]
    assert payload["objection"] is not None
    assert payload["critic_available"] is True
    # 人审面（候选 descriptor）必须能看见结构 diff 与证据引用，不是一句
    # 空洞的「结构变了」；gate 记录（wrapped 函数自建 descriptor，原样
    # 不动）至少带 diff。
    cand_desc = job.candidates[0].descriptor.description
    assert "alpha.thing.notify" in cand_desc
    assert "failure_cluster:" in cand_desc
    assert "outcome_stats:" in cand_desc
    assert "alpha.thing.notify" in result.gate_report.descriptor.description


async def test_gate_red_records_failure_and_closes():
    decider, calls = _counting_decider(value=0)
    proposal = await _proposal()
    job, result = await run_structure_job(
        job_id="job-red", proposal=proposal, suite=_suite(passing=False),
        decider=decider, pacing=_pacing(), confirmation=_confirmation())

    assert result.applied is False
    assert result.reason == "eval_gate_failed"
    assert calls["n"] == 1
    assert job.status is JobStatus.CLOSED
    assert job.failure_of("alpha.play.one:v2") == "eval_gate_failed"
    assert job.ranking is None
    assert job.applied_record("alpha.play.one:v2") is None


# ------------------------------------------------------- 引擎纯度


def test_engine_module_stays_domain_free():
    src = (Path(__file__).resolve().parents[2] / "engine/rsi/structure_optimizer.py").read_text(
        encoding="utf-8")
    tree = ast.parse(src)
    banned = ("thor.packs", "thor.runtime", "thor.domain", "thor.intelligence",
              "thor.platform.infra", "thor.execution", "services")
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith(banned), alias.name
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            assert not module.startswith(banned), module
