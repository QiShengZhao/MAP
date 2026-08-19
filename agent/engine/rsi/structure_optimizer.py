"""L-C 结构级窄通路迁入统一 OptimizationJob + 真实证据源端口（三期批次
3C2-1，docs/phase3/batch3C-plan.md §4）。

F-18/29 建成的 L-C 窄通路（``structure_path.py``）只回答「这次剧本结构
改动允不允许上」；它的提案是谁凭什么提出来的，一直是空的——「无真实
证据的提案生成器只是形状」（§47 Why）。本模块补上这一段：

    证据源端口（失败簇 3B4 / 结算统计 3A0-5）
      → StructureProposal（构造期强制引用证据 + Critic 反向论证）
      → run_structure_job（统一 Job 生命周期，kind="l_c_structure"，
        包一层 apply_structure_change——限速/L-X/人审/gate_change
        全部发生在 wrapped 函数内部，一个调用点不动）

**证据源经端口注入**（域规则）：本模块只定义两个 Protocol 与两个证据
值对象，不知道失败簇存在哪、``decision_outcomes`` 怎么查——真实适配器
活在引擎外（intelligence/infra 层），把 ``agent.engine.failure.cluster.
FailureCluster`` 聚出的簇、结算器落的 ``decision_outcomes`` 统计各自映射
成 ``FailureClusterEvidence``/``OutcomeStatsEvidence`` 再喂进来。
``FailureClusterEvidence.from_cluster`` 是给适配器省事的现成映射（
``FailureCluster`` 本就是引擎内类型，引用它不越界）。

**无证据提案构造期拒绝**（域规则）：``StructureProposal.__post_init__``
要求至少引用一条失败簇或一条结算统计——两类证据是「或」不是「与」，但
两者皆空的提案根本不允许存在，而不是入 Job 或人审时才发现。同理，
``OutcomeStatsEvidence`` 要求 hit+miss ≥ 1：零样本的「统计」什么也没
观测到，不构成证据（``inconclusive``/``confounded`` 不喂进来是结算器侧
``feeds_rsi`` 闸的既有语义，见 ``agent.intelligence.outcome.settler``）。

**提案带反对理由（Goodhart 防护第 3 条）**：``propose_structure_change``
对每个提案强制过一次注入的 ``CriticCaller``（复用 ``agent.engine.loop.
critic`` 的既有端口——Critic 本就是「执行前反向论证」的那个节点），把
``CriticVerdict`` 原样冻进提案。三态语义照抄 critic.py：有反对/无反对/
不可用，**不可用绝不冒充无反对**（``available=False`` 且带 objection 的
组合构造期拒绝，同 ``FailureCluster`` 的 classifier_unavailable 互斥
不变量）。L-C 本就人审强制，人审 UI 从提案上读反对理由与不可用标记。

**纯参数改动指回 L-A**：``PlaybookStructureChange`` 构造期既有语义原样
保持（本模块不重复实现、不放松）——步骤拓扑签名相同的改动在提案进门
之前就被拒绝并指回 ``apply.py``。

**Job 迁入形状**与 ``optimization_adapters``（3C0-2 先例）一致：包一层、
行为不变。绿（applied=True）：record_evaluation（score=eval pass_rate，
reward 由调用方从 3B3 纯函数算好传入）→ rank → mark_applied（gate 批文
原样作 apply 证据，不二次过闸）→ close；红（gate 判红）：record_failure
→ evaluated → close，失败原因终身可查。限速/L-X/人审缺失抛
``RSIPermissionError`` 族，Job 停在 searching 随异常丢弃——与迁入前调用
方直接收异常的处境相同。

引擎层、域无关：不 import ``app.packs``/``app.domain``/
``agent.intelligence`` 下任何东西。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from agent.engine.contracts import ContractError, EvalSuite
from agent.engine.eval.change_gate import ChangeDescriptor, ChangeType
from agent.engine.eval.e2e import PerturbationCheck
from agent.engine.eval.runner import Decider
from agent.engine.failure.cluster import FailureCluster
from agent.engine.loop.critic import CriticCaller, CriticPrompt, CriticVerdict
from agent.engine.registry import ToolRegistry
from agent.engine.rsi.deployment_history import DeploymentHistoryRepo
from agent.engine.rsi.guard import RSIProposal
from agent.engine.rsi.levels import SelfImproveLevel
from agent.engine.rsi.optimization_job import (CandidateEvaluation,
                                             HumanConfirmation,
                                             OptimizationCandidate,
                                             OptimizationJob,
                                             OptimizationObjective,
                                             SearchSpace)
from agent.engine.rsi.pacing import PacingContext
from agent.engine.rsi.structure_path import (PlaybookStructureChange,
                                           StructureApplyResult,
                                           apply_structure_change)

# Job.kind 注册名——L-C 结构级通路的 Job 实现（前两个见
# optimization_adapters 的 l_a_threshold / l_b_prompt_variant）。
STRUCTURE_JOB_KIND = "l_c_structure"


# ============================================================== 证据值对象

@dataclass(frozen=True)
class FailureClusterEvidence:
    """一条对 3B4 失败簇的引用——提案的证据之一。

    ``cluster_signature`` 就是 ``FailureCluster.signature``（normalized_error
    + 版本四元组拼出的分组键，3B4-2 定义），它是失败簇在本仓库里唯一
    已定案的身份标识——「失败簇 ID」的字面落点。``count``/``failure_class``/
    ``summary`` 是给人审看的摘要快照，不是权威数据（权威永远是簇本身）。
    """

    cluster_signature: str
    count: int
    failure_class: str
    summary: str = ""

    def __post_init__(self) -> None:
        if not self.cluster_signature:
            raise ContractError(
                "failure-cluster evidence needs the cluster signature — "
                "an unidentifiable cluster cannot be cited")
        if self.count < 1:
            raise ContractError(
                f"failure-cluster evidence count must be >= 1, "
                f"got {self.count!r} — a cluster of zero failures is not "
                "evidence of anything")
        if not self.failure_class:
            raise ContractError(
                "failure-cluster evidence needs the cluster's failure class")

    @staticmethod
    def from_cluster(cluster: FailureCluster) -> "FailureClusterEvidence":
        """给引擎外适配器的现成映射：簇 → 证据引用。"""
        return FailureClusterEvidence(
            cluster_signature=cluster.signature,
            count=cluster.count,
            failure_class=cluster.heuristic_class.value,
            summary=cluster.normalized_error)

    def citation(self) -> str:
        return (f"failure_cluster:{self.cluster_signature}"
                f" (count={self.count}, class={self.failure_class})")


@dataclass(frozen=True)
class OutcomeStatsEvidence:
    """一条对 3A0-5 结算统计的引用——提案的另一类证据。

    ``stats_key`` 是结算统计标识（适配器自选的确定性编码，典型形态
    ``"{playbook_id}:{window}"``），``target`` 是统计针对的剧本，
    ``hits``/``misses`` 只计 ``feeds_rsi=True`` 的 ``decision_outcomes``
    行——``inconclusive``/``confounded`` 不构成证据是结算器 ``feeds_rsi``
    闸的既有语义，适配器不得把它们混进来充数。
    """

    stats_key: str
    target: str
    window: str
    hits: int
    misses: int

    def __post_init__(self) -> None:
        if not self.stats_key:
            raise ContractError("outcome-stats evidence needs a stats_key")
        if not self.target:
            raise ContractError(
                "outcome-stats evidence needs the target playbook id")
        if not self.window:
            raise ContractError(
                "outcome-stats evidence needs the settlement window")
        if self.hits < 0 or self.misses < 0:
            raise ContractError(
                f"outcome-stats counts must be non-negative, got "
                f"hits={self.hits!r} misses={self.misses!r}")
        if self.hits + self.misses < 1:
            raise ContractError(
                "outcome-stats evidence needs at least one settled sample "
                "(hit or miss) — zero observations are not evidence")

    def citation(self) -> str:
        return (f"outcome_stats:{self.stats_key}"
                f" (window={self.window}, hit={self.hits}, "
                f"miss={self.misses})")


# ============================================================== 证据源端口

class FailureClusterSource(Protocol):
    """失败簇证据源端口（3B4）。真实适配器在引擎外：聚 ``agent.engine.
    failure.cluster.cluster_signals`` 的产出（或未来 fact_failures 表），
    按目标剧本筛出相关簇并映射成 ``FailureClusterEvidence``。"""

    async def clusters_for_target(
            self, target: str) -> tuple[FailureClusterEvidence, ...]:
        ...


class OutcomeStatsSource(Protocol):
    """结算统计证据源端口（3A0-5）。真实适配器在引擎外：查
    ``decision_outcomes``（feeds_rsi=True 的行）按剧本聚合 hit/miss，
    映射成 ``OutcomeStatsEvidence``。"""

    async def stats_for_target(
            self, target: str) -> tuple[OutcomeStatsEvidence, ...]:
        ...


# ============================================================== 提案

@dataclass(frozen=True)
class StructureProposal:
    """一份可进人审的 L-C 结构改动提案。

    构造期不变量：

    1. **必须引用证据**——``failure_clusters``/``outcome_stats`` 至少一者
       非空（两类是「或」不是「与」）。
    2. **必须带 Critic 判定**——``critic`` 是 ``CriticVerdict`` 三态原样
       冻结；``available=False`` 与 ``objection`` 非空互斥（不可用不等于
       说了什么）。
    3. ``guard_proposal.level`` 必须是 L-C——这份 ``RSIProposal`` 是
       apply 时喂给 ``assert_rsi_may_apply`` 的 L-X 闸入参，层级说错会让
       后续门禁按错误层级判。
    4. 结构性由 ``PlaybookStructureChange`` 构造期已保证（纯参数改动在
       那里就被拒并指回 L-A），这里不重复判。

    ``proposal_id`` 确定性派生（``lc_structure:{playbook_id}:v{new}``）——
    3C2-2 拒绝原因回流 Preference 池时用它当 decision 引用，同一提案被
    重复驳回幂等落回同一行。
    """

    change: PlaybookStructureChange
    guard_proposal: RSIProposal
    failure_clusters: tuple[FailureClusterEvidence, ...]
    outcome_stats: tuple[OutcomeStatsEvidence, ...]
    critic: CriticVerdict
    rationale: str = ""
    proposal_id: str = field(init=False, compare=False)

    def __post_init__(self) -> None:
        if not isinstance(self.critic, CriticVerdict):
            raise ContractError(
                "structure proposal requires a CriticVerdict — every "
                "proposal carries its own counter-argument state "
                "(Goodhart guard #3)")
        if not self.critic.available and self.critic.objection is not None:
            raise ContractError(
                "critic unavailable and a recorded objection are mutually "
                "exclusive — an unavailable critic said nothing")
        if not self.failure_clusters and not self.outcome_stats:
            raise ContractError(
                "structure proposal must cite evidence — at least one "
                "failure cluster (3B4) or one outcome-stats reference "
                "(3A0-5); an evidence-free proposal is refused at "
                "construction")
        if self.guard_proposal.level != SelfImproveLevel.L_C.value:
            raise ContractError(
                f"structure proposal guard level must be "
                f"{SelfImproveLevel.L_C.value!r}, got "
                f"{self.guard_proposal.level!r}")
        object.__setattr__(
            self, "proposal_id",
            f"lc_structure:{self.change.new_playbook.id}"
            f":v{self.change.new_playbook.version}")

    def evidence_citation(self) -> str:
        parts = [c.citation() for c in self.failure_clusters]
        parts.extend(s.citation() for s in self.outcome_stats)
        return "; ".join(parts)


async def propose_structure_change(
        *, change: PlaybookStructureChange,
        failure_source: FailureClusterSource,
        outcome_source: OutcomeStatsSource,
        critic_caller: CriticCaller,
        guard_proposal: RSIProposal | None = None,
        rationale: str = "") -> StructureProposal:
    """从真实证据源生成一份 L-C 结构提案。

    两个证据源都会被问一次（按新版剧本的 id）；两者皆空立即拒绝——不
    浪费一次 Critic 调用在注定非法的提案上。``critic_caller`` 抛任何
    异常、或返回了不是 ``CriticVerdict`` 的东西，一律降级成显式的
    ``CriticVerdict.unavailable()``（critic.py 的既有语义：坏了 ≠ 放行，
    这个事实必须被人审看见，不能静默冒充「无异议」）。
    """
    target = change.new_playbook.id
    clusters = tuple(await failure_source.clusters_for_target(target))
    stats = tuple(await outcome_source.stats_for_target(target))
    if not clusters and not stats:
        raise ContractError(
            f"no evidence found for playbook {target!r}: neither failure "
            "clusters (3B4) nor outcome stats (3A0-5) — an evidence-free "
            "structure proposal is refused at construction")

    guard = guard_proposal or RSIProposal(
        level=SelfImproveLevel.L_C.value,
        description=f"playbook {target} structure change: "
                    f"{change.diff.summary()}")

    prompt = CriticPrompt(
        action_name="rsi.playbook_structure_change",
        args={
            "target": target,
            "from_version": change.old_playbook.version,
            "to_version": change.new_playbook.version,
            "diff": change.diff.summary(),
            "evidence": [c.citation() for c in clusters]
                        + [s.citation() for s in stats],
        },
        risk_level=SelfImproveLevel.L_C.value)
    try:
        verdict = await critic_caller(prompt)
    except Exception:  # noqa: BLE001 —— 任何失败都折叠成显式不可用态
        verdict = CriticVerdict.unavailable()
    if not isinstance(verdict, CriticVerdict):
        verdict = CriticVerdict.unavailable()

    return StructureProposal(
        change=change, guard_proposal=guard,
        failure_clusters=clusters, outcome_stats=stats,
        critic=verdict, rationale=rationale)


# ============================================================== Job 迁入

async def run_structure_job(
        *, job_id: str,
        proposal: StructureProposal,
        suite: EvalSuite, decider: Decider,
        pacing: PacingContext,
        confirmation: HumanConfirmation | None,
        history_repo: DeploymentHistoryRepo | None = None,
        perturbation: PerturbationCheck | None = None,
        registry: ToolRegistry | None = None,
        policy: Any = None,
        reward: float = 0.0,
        experiment_id: str | None = None,
        ) -> tuple[OptimizationJob, StructureApplyResult]:
    """L-C 结构级通路作为第三个 Job 实现（kind=``l_c_structure``）。

    「迁入」= 包一层，行为不变（3C0-2 先例）：限速→L-X→人审→
    ``gate_change`` 全部发生在 ``apply_structure_change`` 内部，调用点
    一个不动。``confirmation`` 没有默认值——L-C 人审强制，调用方必须显式
    表态；传 ``None`` = 明知没有人点确认，wrapped 函数抛
    ``RSIPermissionError``，与迁入前 ``human_confirmed=False`` 同一行为。
    三要素留痕存进 Job（``AppliedRecord.confirmation``）。

    搜索空间 = 新版本号的单点类别维：L-C 雏形每轮只有一个结构候选
    （不做自动结构搜索——那是 3C3+ 的事），空间如实只声明它。
    ``reward`` 由调用方从 3B3 纯函数算好传入，缺省 0.0。
    """
    change = proposal.change
    new = change.new_playbook
    objection = proposal.critic.objection

    space = SearchSpace(choices={"playbook_version": (str(new.version),)})
    candidate = OptimizationCandidate(
        candidate_id=f"{new.id}:v{new.version}",
        descriptor=ChangeDescriptor(
            change_type=ChangeType.PLAYBOOK,
            rsi_level=SelfImproveLevel.L_C,
            target=new.id,
            description=(
                f"{proposal.guard_proposal.description or (new.id + ' structure change')}"
                f" | diff: {change.diff.summary()}"
                f" | evidence: {proposal.evidence_citation()}")),
        search_space=space,
        params={"playbook_version": str(new.version)},
        payload={
            "diff": change.diff.summary(),
            "failure_clusters": [c.cluster_signature
                                 for c in proposal.failure_clusters],
            "outcome_stats": [s.stats_key for s in proposal.outcome_stats],
            "objection": objection.reason if objection else None,
            "objection_confidence":
                objection.confidence if objection else None,
            "critic_available": proposal.critic.available,
            "rationale": proposal.rationale,
        },
        experiment_id=experiment_id)

    job = OptimizationJob(
        job_id=job_id, kind=STRUCTURE_JOB_KIND,
        objective=OptimizationObjective(
            metric="eval_pass_rate", direction="maximize",
            description=proposal.guard_proposal.description),
        search_space=space)
    job.start_search()
    job.add_candidate(candidate)

    # wrapped 通路原样调用：限速→L-X→人审→gate_change 全在里面。
    # 异常（限速/L-X/人审缺失）原样上抛，Job 随异常丢弃。
    result = await apply_structure_change(
        change, proposal=proposal.guard_proposal,
        suite=suite, decider=decider, pacing=pacing,
        human_confirmed=confirmation is not None,
        history_repo=history_repo, perturbation=perturbation,
        registry=registry, policy=policy)

    if result.applied:
        rate = result.gate_report.eval_report.pass_rate
        if rate is None:
            raise ContractError(
                f"structure job {job_id!r}: eval report has no samples yet "
                "the change was applied — upstream gate invariants are "
                "broken")
        job.record_evaluation(candidate.candidate_id, CandidateEvaluation(
            score=rate, reward=reward))
        job.mark_evaluated()
        job.rank()
        job.mark_applied(candidate.candidate_id,
                         gate_report=result.gate_report,
                         confirmation=confirmation)
    else:
        job.record_failure(candidate.candidate_id, result.reason)
        job.mark_evaluated()
    job.close()
    return job, result
