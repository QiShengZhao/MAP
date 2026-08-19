"""L-A/L-B 现有通路迁入统一 OptimizationJob（三期批次 3C0-2）。

「迁入」的精确含义：**包一层，行为不变**。两个 adapter 各自把 wrapped
函数（``apply.apply_threshold_proposal`` / ``text_path.apply_prompt_
variant``）用**完全相同的参数语义**调一次——限速（pacing）、L-X 闸
（guard）、人审前置、``gate_change`` 门禁全部发生在 wrapped 函数内部，
调用点一个都不动、一道都不加不减。adapter 只做两件事：

1. 把这次单候选 apply 装进 Job 生命周期：created→searching（登记
   candidate）→evaluated（wrapped 结果如实记 evaluation 或 failure）
   →ranked→applied→closed；红闸走 evaluated→closed 收尾，candidate 记
   failed 不静默丢弃。
2. 把 wrapped 通路里 ``gate_change()`` 产出的批文原样交给
   ``job.mark_applied`` 作 apply 证据——Job 层「无批文不 apply」的域规则
   因此天然满足，不需要（也不允许）第二次过闸。

**human_confirmed 形态升级（转-4）**：adapter 收 ``HumanConfirmation``
值对象（谁/何时/身份）而不是裸布尔；传给 wrapped 函数时降解为布尔
（``confirmation is not None``），wrapped 语义因此严格不变——L-B 缺人点
确认仍由 wrapped 函数抛 ``RSIPermissionError``，L-A 的 L-C 级人审同理。
三要素留痕存进 Job（``AppliedRecord.confirmation``），落库由
``app.infra.optimization_repo`` 负责。

**reward 参数**：Ranking 依据 = Score + Reward（§47）。reward 由调用方从
3B3 reward 纯函数（``agent.intelligence.reward.compute.compute_reward`` 的
``scalar_value``）算好传入；本模块域无关，不知道去哪拼 RewardSpec 的
信号，缺省 0.0（现有 L-A/L-B 通路本就没有 reward 参与——迁入不改变
排序行为，单候选下 reward 也不影响任何判定）。

异常通道与 wrapped 函数一致：限速/L-X/人审缺失抛 ``RSIPermissionError``
族（此时 Job 停在 searching，随异常一起被丢弃——没有任何东西落地，
与迁入前调用方直接收异常的处境相同）；gate 红是正当结局，走返回值。

引擎层、域无关：不 import ``app.packs`` 下任何东西。
"""
from __future__ import annotations

from typing import Any

from agent.engine.contracts import ContractError, EvalSuite, Playbook
from agent.engine.eval.change_gate import ChangeDescriptor, ChangeType
from agent.engine.eval.e2e import PerturbationCheck
from agent.engine.eval.runner import Decider
from agent.engine.registry import ToolRegistry
from agent.engine.rsi.apply import ApplyResult, RebuildFn, \
    apply_threshold_proposal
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
from agent.engine.rsi.text_path import (PromptVariant, TextApplyResult,
                                      apply_prompt_variant)
from agent.engine.rsi.code_path import (SandboxReport, ToolCodeApplyResult,
                                      ToolCodeChange, apply_tool_code_change)

# Job.kind 注册名——前两个 Job 实现（§16 清单的 L-A 参数级 / L-B Prompt）。
THRESHOLD_JOB_KIND = "l_a_threshold"
PROMPT_VARIANT_JOB_KIND = "l_b_prompt_variant"


def _pass_rate_score(report: Any, *, context: str) -> float:
    """从 SuiteReport 提取 ranking 用的 score（pass_rate ∈ [0,1]）。

    applied=True 必然跑过非空 eval（``gate_passed`` 对空集显式判 False），
    pass_rate 不可能是 None——真是 None 说明上游不变量已破，必须响，
    不能悄悄补 0（「判据静默做错事」预防）。
    """
    rate = report.pass_rate
    if rate is None:
        raise ContractError(
            f"{context}: eval report has no samples yet the change was "
            "applied — upstream gate invariants are broken")
    return rate


def _resolve_and_close(job: OptimizationJob, candidate_id: str, *,
                       applied: bool, reason: str, score: float | None,
                       reward: float, gate_report,
                       confirmation: HumanConfirmation | None) -> None:
    """wrapped 结果 → Job 生命周期收尾（绿：rank+apply；红：failed）。"""
    if applied:
        job.record_evaluation(candidate_id, CandidateEvaluation(
            score=score if score is not None else 0.0, reward=reward))
        job.mark_evaluated()
        job.rank()
        job.mark_applied(candidate_id, gate_report=gate_report,
                         confirmation=confirmation)
    else:
        job.record_failure(candidate_id, reason)
        job.mark_evaluated()
    job.close()


async def run_threshold_job(
        *, job_id: str,
        proposal: RSIProposal,
        old_playbook: Playbook,
        old_value: float, new_value: float,
        tighter_direction: str,
        rebuild: RebuildFn,
        eval_suite: EvalSuite, decider: Decider,
        pacing: PacingContext,
        confirmation: HumanConfirmation | None = None,
        history_repo: DeploymentHistoryRepo | None = None,
        perturbation: PerturbationCheck | None = None,
        registry: ToolRegistry | None = None,
        policy: Any = None,
        reward: float = 0.0,
        search_space: SearchSpace | None = None,
        experiment_id: str | None = None,
        ) -> tuple[OptimizationJob, ApplyResult]:
    """L-A 参数级通路作为第一个 Job 实现。

    ``search_space`` 缺省为 ``[min(old,new), max(old,new)]`` 单维区间——
    「这次提案自身声明的移动范围」；调用方可传更紧的空间，此时越界候选
    在**构造期**（wrapped 通路被调用之前）报错。``confirmation`` 对应
    wrapped 函数的 ``human_approved``（L-A 缺省不需人审，L-C 级剧本结构
    改动需要——由 wrapped 函数内的层级门禁判定，这里不重复判）。
    """
    space = search_space or SearchSpace(bounds={
        "threshold": (min(old_value, new_value), max(old_value, new_value))})
    candidate = OptimizationCandidate(
        candidate_id=f"{old_playbook.id}:v{old_playbook.version + 1}",
        descriptor=ChangeDescriptor(
            change_type=ChangeType.PLAYBOOK,
            rsi_level=SelfImproveLevel(proposal.level),
            target=old_playbook.id,
            description=proposal.description),
        search_space=space,
        params={"threshold": new_value},
        payload={"old_value": old_value, "new_value": new_value,
                 "tighter_direction": tighter_direction},
        experiment_id=experiment_id)

    job = OptimizationJob(job_id=job_id, kind=THRESHOLD_JOB_KIND,
                          objective=OptimizationObjective(
                              metric="eval_pass_rate", direction="maximize",
                              description=proposal.description),
                          search_space=space)
    job.start_search()
    job.add_candidate(candidate)

    # wrapped 通路原样调用：限速→L-X→层级门禁→方向核验→gate_change 全部
    # 在里面，一个调用点不动。异常（限速/L-X/人审）原样上抛。
    result = await apply_threshold_proposal(
        proposal, old_playbook=old_playbook,
        old_value=old_value, new_value=new_value,
        tighter_direction=tighter_direction,  # type: ignore[arg-type]
        rebuild=rebuild, eval_suite=eval_suite, decider=decider,
        pacing=pacing, human_approved=confirmation is not None,
        history_repo=history_repo, perturbation=perturbation,
        registry=registry, policy=policy)

    _resolve_and_close(
        job, candidate.candidate_id,
        applied=result.applied, reason=result.reason,
        score=(_pass_rate_score(result.eval_report,
                                context=f"threshold job {job_id!r}")
               if result.applied else None),
        reward=reward, gate_report=result.gate_report,
        confirmation=confirmation)
    return job, result


async def run_prompt_variant_job(
        *, job_id: str,
        variant: PromptVariant,
        proposal: RSIProposal,
        suite: EvalSuite, decider: Decider,
        pacing: PacingContext,
        playbook: Playbook,
        confirmation: HumanConfirmation | None,
        history_repo: DeploymentHistoryRepo | None = None,
        perturbation: PerturbationCheck | None = None,
        registry: ToolRegistry | None = None,
        policy: Any = None,
        reward: float = 0.0,
        experiment_id: str | None = None,
        ) -> tuple[OptimizationJob, TextApplyResult]:
    """L-B 文本级通路作为第二个 Job 实现。

    ``confirmation`` 没有默认值——L-B 雏形定义就是「人点确认上线」，
    调用方必须显式表态（传 None = 明知没有人点确认，wrapped 函数会抛
    ``RSIPermissionError``，与迁入前 ``human_confirmed=False`` 完全同一
    行为）。搜索空间 = 这个变体版本的单点类别维：L-B 雏形每轮只有一个
    变体（不做自动 prompt 优化器），空间如实只声明它。
    """
    space = SearchSpace(choices={"prompt_version": (str(variant.version),)})
    candidate = OptimizationCandidate(
        candidate_id=f"{variant.prompt_id}:v{variant.version}",
        descriptor=ChangeDescriptor(
            change_type=ChangeType.PROMPT,
            rsi_level=SelfImproveLevel.L_B,
            target=variant.prompt_id,
            description=proposal.description
            or f"prompt {variant.prompt_id} v{variant.parent_version}"
               f"->v{variant.version}"),
        search_space=space,
        params={"prompt_version": str(variant.version)},
        payload={"text": variant.text,
                 "parent_version": variant.parent_version},
        experiment_id=experiment_id)

    job = OptimizationJob(job_id=job_id, kind=PROMPT_VARIANT_JOB_KIND,
                          objective=OptimizationObjective(
                              metric="eval_pass_rate", direction="maximize",
                              description=proposal.description),
                          search_space=space)
    job.start_search()
    job.add_candidate(candidate)

    result = await apply_prompt_variant(
        variant, proposal=proposal, suite=suite, decider=decider,
        pacing=pacing, playbook=playbook,
        human_confirmed=confirmation is not None,
        history_repo=history_repo, perturbation=perturbation,
        registry=registry, policy=policy)

    _resolve_and_close(
        job, candidate.candidate_id,
        applied=result.applied, reason=result.reason,
        score=(_pass_rate_score(result.gate_report.eval_report,
                                context=f"prompt variant job {job_id!r}")
               if result.applied else None),
        reward=reward, gate_report=result.gate_report,
        confirmation=confirmation)
    return job, result


async def run_code_job(
        *, job_id: str, change: ToolCodeChange,
        sandbox: SandboxReport | None, proposal: RSIProposal,
        suite: EvalSuite, decider: Decider, pacing: PacingContext,
        playbook: Playbook, human_confirmed: bool,
        history_repo: DeploymentHistoryRepo | None = None,
        perturbation: PerturbationCheck | None = None,
        registry: ToolRegistry | None = None, policy: Any = None,
        reward: float = 0.0, experiment_id: str | None = None,
        confirmation: HumanConfirmation | None = None,
        ) -> tuple[OptimizationJob, ToolCodeApplyResult]:
    """Migrate the L-D code path into the unified OptimizationJob.

    ``apply_tool_code_change`` remains the single owner of sandbox, pacing,
    L-X, human review and ``gate_change``.  This adapter only records the
    candidate/evaluation and therefore cannot turn a failed sandbox or gate
    into an applied candidate.  ``confirmation`` is the typed audit value;
    the legacy boolean is retained solely for the wrapped L-D signature.
    """
    if human_confirmed and confirmation is None:
        raise ContractError(
            "L-D OptimizationJob apply requires a HumanConfirmation audit "
            "record; pass who/when/role rather than a bare approval boolean")
    if confirmation is not None and not human_confirmed:
        raise ContractError(
            "a provided HumanConfirmation cannot be paired with a false "
            "human_confirmed flag")
    space = SearchSpace(choices={"tool_version": (str(change.new_tool.version),)})
    candidate = OptimizationCandidate(
        candidate_id=f"{change.new_tool.name}:v{change.new_tool.version}",
        descriptor=ChangeDescriptor(
            change_type=ChangeType.TOOL, rsi_level=SelfImproveLevel.L_D,
            target=change.new_tool.name,
            description=proposal.description),
        search_space=space, params={"tool_version": str(change.new_tool.version)},
        payload={"generated_by": "rsi", "sandbox_backend": (
            sandbox.sandbox_backend if sandbox is not None else "missing")},
        experiment_id=experiment_id)
    job = OptimizationJob(
        job_id=job_id, kind="l_d_code",
        objective=OptimizationObjective(metric="eval_pass_rate",
                                        direction="maximize",
                                        description=proposal.description),
        search_space=space)
    job.start_search()
    job.add_candidate(candidate)

    result = await apply_tool_code_change(
        change, sandbox=sandbox, proposal=proposal, suite=suite,
        decider=decider, pacing=pacing, playbook=playbook,
        human_confirmed=human_confirmed, history_repo=history_repo,
        perturbation=perturbation, registry=registry, policy=policy)
    if result.applied:
        report = result.gate_report.eval_report if result.gate_report else None
        score = _pass_rate_score(report, context=f"code job {job_id!r}")
        job.record_evaluation(candidate.candidate_id,
                              CandidateEvaluation(score=score, reward=reward))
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
