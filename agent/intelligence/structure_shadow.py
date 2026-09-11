"""L-C shadow 验证例：一条真实提案的 人审→version+1→gate→shadow 全链
（三期批次 3C2-2，docs/phase3/batch3C-plan.md §4）。

3C2-1 建好了「证据 → 提案 → 统一 Job → gate」的引擎侧通路；本模块是它
在平台侧的**验证例编排**——把一条 ``StructureProposal`` 依次推过：

    1. 人审（``HumanReviewDecision``，批准强制 HumanConfirmation 三要素）
       └─ 拒绝 → 拒绝原因回流 Preference 池（3B3 preference_pairs，
          经 ``ingest_rejection`` 直接参数分支，decision 引用 =
          ``proposal.proposal_id``，确定性可重放 → 同一提案重复驳回
          幂等落回同一行），链路终止。
    2. version+1（3A0-4 版本表 ``playbook_versions``，经
       ``write_playbook_version`` Authority 写入服务——新版剧本定义先
       落为权威版本行，再谈上线；gate 若判红，这行版本记录如实留存
       「曾有一版被人批准但没过闸」的历史，不回收）。
    3. gate（``run_structure_job``——限速→L-X→人审→``gate_change``
       全在 wrapped 通路里，唯一准入闸不旁路）
       └─ gate 判红 → 拒绝原因（``gate_rejected:<reason>``）同样回流
          Preference 池，链路终止。
    4. shadow（``ROLLOUT_STAGES`` 的第二级 ``prod_shadow``——改进路径
       sim→prod_shadow→canary→full 不得跳级；**本验证例止步于 shadow**，
       canary/full 是后续批次的运营决策，不在这里自动推进）。shadow
       执行本身经 ``ShadowRunner`` 端口注入——本模块不知道影子怎么跑
       （真实实现可参照 ``agent.execution.shadow_eval`` 的「失败不外抛、
       不影响生产」哲学），只如实记录端口返回的报告；``ok=False`` 的
       shadow 报告原样保留在结果里，交给人/后续任务判断，不在本层升级
       成异常也不静默丢弃。

事务边界：本模块不 ``commit``——``ingest_rejection``/
``write_playbook_version`` 都只 ``flush``，与仓库 service 函数一贯风格
一致，边界交给调用方。

为什么放 ``agent/intelligence`` 而不是引擎：这条链要写 3A0-4 版本表
（``app.domain``）与 3B3 preference 池（``agent.intelligence``），引擎层
域无关、不 import 这两处；引擎侧只交付端口与 Job（3C2-1），平台侧在
这里把它们接成一条可验证的全链。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from agent.domain.preference_models import PreferencePair
from agent.domain.version_models import PlaybookVersion, write_playbook_version
from agent.engine.contracts import ContractError, EvalSuite, Playbook
from agent.engine.eval.e2e import PerturbationCheck
from agent.engine.eval.runner import Decider
from agent.engine.registry import ToolRegistry
from agent.engine.rsi.deployment_history import DeploymentHistoryRepo
from agent.engine.rsi.levels import ROLLOUT_STAGES
from agent.engine.rsi.optimization_job import HumanConfirmation, OptimizationJob
from agent.engine.rsi.pacing import PacingContext
from agent.engine.rsi.structure_optimizer import (StructureProposal,
                                                run_structure_job)
from agent.engine.rsi.structure_path import (PlaybookStructureChange,
                                           StructureApplyResult)
from agent.intelligence.preference.ingest import ingest_rejection

# 链路三种终局。prod_shadow 直接取 ROLLOUT_STAGES 的第二级——不自定义
# 字符串，改进路径的阶段命名只有 levels.py 一个权威来源。
STAGE_REJECTED_HUMAN = "rejected_human_review"
STAGE_REJECTED_GATE = "rejected_gate"
STAGE_PROD_SHADOW = ROLLOUT_STAGES[1]


@dataclass(frozen=True)
class HumanReviewDecision:
    """一次人审结论。批准/拒绝两态互斥且各自证据强制：

    - ``approved=True`` → 必须携带 ``HumanConfirmation`` 三要素（转-4，
      裸布尔/None 拒收），且不得夹带拒绝理由；
    - ``approved=False`` → 必须给 ``rejection_reason``（正是回流
      Preference 池的那个原因），且不得夹带确认留痕。
    """

    approved: bool
    confirmation: Any = None
    rejection_reason: str = ""

    def __post_init__(self) -> None:
        if self.approved:
            if not isinstance(self.confirmation, HumanConfirmation):
                raise ContractError(
                    "an approval requires a HumanConfirmation value object "
                    "(who/when/role) — a bare bool or None carries no "
                    "audit trail (转-4)")
            if self.rejection_reason:
                raise ContractError(
                    "an approval must not carry a rejection reason — "
                    "the two verdicts are mutually exclusive")
        else:
            if not self.rejection_reason:
                raise ContractError(
                    "a rejection needs a reason — the reason is exactly "
                    "what flows back into the preference pool")
            if self.confirmation is not None:
                raise ContractError(
                    "a rejection must not carry a confirmation — "
                    "the two verdicts are mutually exclusive")


@dataclass(frozen=True)
class ShadowRunReport:
    """Shadow 阶段的执行报告——端口返回什么就记什么，本层不加工。"""

    ok: bool
    detail: str = ""


class ShadowRunner(Protocol):
    """Shadow 执行端口。真实实现在接线任务里提供（参照
    ``agent.execution.shadow_eval`` 的不外抛哲学）；测试注入假件。"""

    async def run_shadow(
            self, change: PlaybookStructureChange) -> ShadowRunReport:
        ...


@dataclass(frozen=True)
class StructureShadowResult:
    """全链的一次落地结论。``stage`` 三值：

    - ``rejected_human_review``：人审拒绝，原因已回流 Preference 池；
    - ``rejected_gate``：人批了、版本行已写，但 gate 判红——gate 原因
      已回流 Preference 池；
    - ``prod_shadow``：全链走通，改动 applied 且 shadow 已跑（报告
      好坏原样在 ``shadow`` 里）。canary/full 不在本验证例范围。
    """

    stage: str
    proposal: StructureProposal
    version_row: PlaybookVersion | None
    job: OptimizationJob | None
    apply_result: StructureApplyResult | None
    shadow: ShadowRunReport | None
    preference_pair: PreferencePair | None


def playbook_definition(playbook: Playbook) -> dict:
    """把引擎态 ``Playbook`` 序列化成版本表能存的 JSON 定义。

    覆盖结构与参数两面（版本表是内容快照的 Authority，不是只存结构
    签名）；``Expr`` 存 ``source`` 文本——版本行要回答「当时这条剧本长
    什么样」，编译产物不可序列化也不需要序列化。
    """
    return {
        "id": playbook.id,
        "version": playbook.version,
        "domain": playbook.domain,
        "trigger": {"signal": playbook.trigger.signal,
                    "condition": playbook.trigger.condition.source},
        "activation_lag": playbook.activation_lag,
        "observation_window": playbook.observation_window,
        "attribution": playbook.attribution,
        "candidate_actions": [
            {"tool": a.tool, "version": a.version,
             "param_space": dict(a.param_space)}
            for a in playbook.candidate_actions],
        "expected_effect": {
            "signal": playbook.expected_effect.signal,
            "direction": playbook.expected_effect.direction,
            "min_delta": playbook.expected_effect.min_delta},
        "guards": [g.source for g in playbook.guards],
    }


def _proposal_snapshot(proposal: StructureProposal) -> dict:
    """回流 Preference 池的 rejected 侧快照——带上证据引用/diff/反对
    理由，让这条驳回记录对下游偏好学习有信息量，不是一个光秃秃的 id。"""
    objection = proposal.critic.objection
    return {
        "proposal_id": proposal.proposal_id,
        "playbook_id": proposal.change.new_playbook.id,
        "from_version": proposal.change.old_playbook.version,
        "to_version": proposal.change.new_playbook.version,
        "diff": proposal.change.diff.summary(),
        "failure_clusters": [c.cluster_signature
                             for c in proposal.failure_clusters],
        "outcome_stats": [s.stats_key for s in proposal.outcome_stats],
        "objection": objection.reason if objection else None,
        "critic_available": proposal.critic.available,
        "rationale": proposal.rationale,
    }


async def run_structure_shadow_validation(
        session, *, tenant_id: str,
        proposal: StructureProposal,
        review: HumanReviewDecision,
        job_id: str,
        suite: EvalSuite, decider: Decider,
        pacing: PacingContext,
        shadow_runner: ShadowRunner,
        history_repo: DeploymentHistoryRepo | None = None,
        perturbation: PerturbationCheck | None = None,
        registry: ToolRegistry | None = None,
        policy: Any = None,
        reward: float = 0.0) -> StructureShadowResult:
    """把一条 L-C 结构提案推过 人审→version+1→gate→shadow 全链。

    流程与终局见模块 docstring。``session`` 是 PLATFORM 侧
    ``AsyncSession``（版本表与 preference 池同库）；不在这里 commit。
    """
    if not tenant_id:
        raise ContractError("shadow validation requires a tenant_id")

    # 1. 人审。拒绝 → 原因回流 Preference 池，链路终止。
    if not review.approved:
        pair = await ingest_rejection(
            session, tenant_id=tenant_id,
            decision_id=proposal.proposal_id,
            reason=review.rejection_reason,
            snapshot=_proposal_snapshot(proposal))
        return StructureShadowResult(
            stage=STAGE_REJECTED_HUMAN, proposal=proposal,
            version_row=None, job=None, apply_result=None, shadow=None,
            preference_pair=pair)

    # 2. version+1：新版剧本定义落 3A0-4 Authority 版本行。
    new = proposal.change.new_playbook
    version_row = await write_playbook_version(
        session, tenant_id=tenant_id, playbook_id=new.id,
        version=new.version, definition=playbook_definition(new),
        created_by=review.confirmation.confirmed_by,
        change_reason=(f"L-C structure change "
                       f"v{proposal.change.old_playbook.version}->"
                       f"v{new.version} | {proposal.change.diff.summary()}"))

    # 3. gate：统一 Job 包一层 apply_structure_change（限速→L-X→人审→
    #    gate_change 全在里面）。判红 → gate 原因回流 Preference 池。
    job, apply_result = await run_structure_job(
        job_id=job_id, proposal=proposal, suite=suite, decider=decider,
        pacing=pacing, confirmation=review.confirmation,
        history_repo=history_repo, perturbation=perturbation,
        registry=registry, policy=policy, reward=reward)

    if not apply_result.applied:
        pair = await ingest_rejection(
            session, tenant_id=tenant_id,
            decision_id=proposal.proposal_id,
            reason=f"gate_rejected:{apply_result.reason}",
            snapshot=_proposal_snapshot(proposal))
        return StructureShadowResult(
            stage=STAGE_REJECTED_GATE, proposal=proposal,
            version_row=version_row, job=job, apply_result=apply_result,
            shadow=None, preference_pair=pair)

    # 4. shadow：改进路径第二级，本验证例的终点（不自动推进 canary）。
    shadow = await shadow_runner.run_shadow(proposal.change)
    return StructureShadowResult(
        stage=STAGE_PROD_SHADOW, proposal=proposal,
        version_row=version_row, job=job, apply_result=apply_result,
        shadow=shadow, preference_pair=None)
