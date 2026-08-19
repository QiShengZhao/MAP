"""L-B 变体搜索统一 Job（三期批次 3C1-1：生成 N 变体 → Eval 打分 →
人审确认 → apply）。

第三个 Job kind（``l_b_prompt_search``），参照 ``optimization_adapters``
的迁入先例但**独立成模块**——那两个 adapter 是「单候选、包一层、行为
不变」的迁入；本模块是 L-B 的升级形态：一次 Job 里真正有 N 个候选在
竞争。与 adapter 先例共享的纪律原样保留：

- **text_path 的门禁一道不减**：apply 只走 ``apply_prompt_variant``
  （限速 → L-X → 人点确认 → ``gate_change`` 全在里面，调用点不动）。
  搜索期的打分用 ``run_suite(include_held_out=False)``——RSI 迭代全程
  不可见 held-out（§6），最终 gate 由 wrapped 通路 ``gate_change`` 全量
  跑，判据不在本模块重算。
- **预算熔断先于一切**：``VariantBudget.assert_allows`` 在生成器被调用
  之前执行，超限=拒绝生成（LLM 一个调用都不发），不静默截断。
- **不静默丢弃**：生成失败的槽落成 Job 里的 failed candidate（带原因，
  payload 记 ``generation_failure``）；打分抛错的候选记
  ``record_failure``（``eval error: ...``）——每个槽的下场终身可查。
- **谱系留痕**：每个候选的 ``payload["provenance"]`` 带 meta-prompt
  version_tag（``VariantProvenance.to_payload``）——meta-prompt 版本化
  落谱系记录的落点。
- 人审缺失仍由 text_path 拦（``RSIPermissionError``，与迁入前完全同一
  行为）；gate 红是正当结局走返回值 ``applied=False``。

**decider_factory 边界**：与 ``text_path`` 的 decider 边界同理——引擎
不知道 prompt 文本怎么嵌进一次决策调用，调用方（domain pack）提供
「变体 → 已编码该变体语义的 decider」工厂；搜索期打分与 apply 期的
``gate_change`` 用同一工厂产物，保证「排名依据的分」和「过闸依据的
分」出自同一个被测形态。

全部候选都 failed 时 Job 走 evaluated→closed 收尾（ADR-12 的唯一非线性
例外），返回 ``(job, None)``——「没有可 apply 的东西」是显式结局。

引擎层、域无关：不 import ``app.packs`` / ``app.runtime`` 下任何东西。
"""
from __future__ import annotations

from typing import Any, Protocol

from agent.engine.contracts import ContractError, EvalSuite, Playbook
from agent.engine.eval.change_gate import ChangeDescriptor, ChangeType
from agent.engine.eval.e2e import PerturbationCheck
from agent.engine.eval.runner import Decider, run_suite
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
from agent.engine.rsi.text_path import (PromptVariant, TextApplyResult,
                                      apply_prompt_variant)
from agent.engine.rsi.variant_generation import (VariantBudget,
                                               VariantGenerationOutcome,
                                               VariantGenerator)

# 第三个 Job kind（前两个见 optimization_adapters）。
PROMPT_SEARCH_JOB_KIND = "l_b_prompt_search"


class DeciderFactory(Protocol):
    """「变体 → 已编码该变体语义的 decider」工厂，由调用方（domain
    pack）提供——见模块 docstring 的 decider 边界。"""

    def __call__(self, variant: PromptVariant) -> Decider: ...


def _validate_outcome(base: PromptVariant,
                      outcome: VariantGenerationOutcome) -> None:
    """不信任任意 VariantGenerator 实现：谱系与槽位在入 Job 前复核。"""
    if outcome.base.prompt_id != base.prompt_id:
        raise ContractError(
            f"generator returned an outcome for base "
            f"{outcome.base.prompt_id!r}, expected {base.prompt_id!r}")
    if not outcome.variants and not outcome.failures:
        raise ContractError(
            "generator produced neither variants nor failures — an empty "
            "generation round must be explicit, not silent")
    for gv in outcome.variants:
        if gv.variant.prompt_id != base.prompt_id \
                or gv.variant.parent_version != base.version:
            raise ContractError(
                f"generated variant in slot {gv.slot_id!r} "
                f"({gv.variant.prompt_id!r} v{gv.variant.parent_version}"
                f"->v{gv.variant.version}) does not extend the lineage of "
                f"base {base.prompt_id!r} v{base.version}")


async def run_prompt_search_job(
        *, job_id: str,
        base: PromptVariant,
        n_variants: int,
        generator: VariantGenerator,
        budget: VariantBudget,
        proposal: RSIProposal,
        suite: EvalSuite,
        decider_factory: DeciderFactory,
        pacing: PacingContext,
        playbook: Playbook,
        confirmation: HumanConfirmation | None,
        history_repo: DeploymentHistoryRepo | None = None,
        perturbation: PerturbationCheck | None = None,
        registry: ToolRegistry | None = None,
        policy: Any = None,
        reward: float = 0.0,
        held_out_salt: str = "",
        experiment_id: str | None = None,
        ) -> tuple[OptimizationJob, TextApplyResult | None]:
    """L-B 变体搜索全链路。见模块 docstring。

    ``confirmation`` 没有默认值——与 ``run_prompt_variant_job`` 同理：
    L-B 定义就是人点确认上线，调用方必须显式表态；传 None = 明知没有
    人点确认，apply 一步会被 text_path 抛 ``RSIPermissionError`` 拦下
    （此时 Job 随异常丢弃，没有任何东西落地）。

    返回 ``(job, result)``：``result is None`` 当且仅当没有走到 apply
    （全部候选 failed）；gate 红时 ``result.applied is False``。
    """
    # 0. 预算熔断——先于生成器调用，超限一个 LLM 调用都不发
    budget.assert_allows(n_variants)

    # 1. 生成 N 变体（端口注入；失败槽显式带原因）
    outcome = await generator.generate(base, n_variants)
    _validate_outcome(base, outcome)

    # 2. 装进统一 Job：每个槽（成功或失败）都是一个 candidate
    slots = tuple(sorted(
        [gv.slot_id for gv in outcome.variants]
        + [f.slot_id for f in outcome.failures]))
    space = SearchSpace(choices={"variant_slot": slots})
    description = (proposal.description
                   or f"prompt {base.prompt_id} "
                      f"v{base.version}->v{base.version + 1} search")

    def _candidate(slot_id: str, payload: dict) -> OptimizationCandidate:
        return OptimizationCandidate(
            candidate_id=(f"{base.prompt_id}:v{base.version + 1}:"
                          f"{slot_id}"),
            descriptor=ChangeDescriptor(
                change_type=ChangeType.PROMPT,
                rsi_level=SelfImproveLevel.L_B,
                target=base.prompt_id,
                description=description),
            search_space=space,
            params={"variant_slot": slot_id},
            payload=payload,
            experiment_id=experiment_id)

    job = OptimizationJob(
        job_id=job_id, kind=PROMPT_SEARCH_JOB_KIND,
        objective=OptimizationObjective(
            metric="eval_pass_rate", direction="maximize",
            description=description),
        search_space=space)
    job.start_search()

    by_candidate: dict[str, Any] = {}
    for gv in outcome.variants:
        candidate = _candidate(gv.slot_id, payload={
            "text": gv.variant.text,
            "parent_version": gv.variant.parent_version,
            "provenance": gv.provenance.to_payload()})
        job.add_candidate(candidate)
        by_candidate[candidate.candidate_id] = gv
    for failure in outcome.failures:
        candidate = _candidate(failure.slot_id, payload={
            "generation_failure": failure.reason,
            "raw_response": failure.raw_response})
        job.add_candidate(candidate)
        job.record_failure(candidate.candidate_id, failure.reason)

    # 3. Eval 打分（RSI 迭代：held-out 不可见；打分失败记 failed 带原因）
    for candidate_id, gv in by_candidate.items():
        decider = decider_factory(gv.variant)
        try:
            report = await run_suite(
                suite, decider, include_held_out=False,
                held_out_salt=held_out_salt, registry=registry,
                policy=policy)
        except Exception as e:  # noqa: BLE001 —— 域规则：失败记录在案，
            # 不静默丢弃、不让单个候选的打分事故吞掉整轮搜索
            job.record_failure(candidate_id,
                               f"eval error: {type(e).__name__}: {e}")
            continue
        rate = report.visible_pass_rate
        if rate is None:
            job.record_failure(
                candidate_id,
                "eval produced no visible samples — a score over zero "
                "cases would be fabricated")
            continue
        job.record_evaluation(candidate_id, CandidateEvaluation(
            score=rate, reward=reward))
    job.mark_evaluated()

    # 4. 全败收尾：evaluated→closed（ADR-12 唯一非线性例外），显式返回
    if not any(job.evaluation_of(c.candidate_id) is not None
               for c in job.candidates):
        job.close()
        return job, None

    # 5. 排名 → top 候选走 text_path 窄通路 apply（门禁一道不减：限速/
    #    L-X/人点确认/gate_change 全在 wrapped 函数内部；人审缺失在这里
    #    抛 RSIPermissionError，与迁入前完全同一行为）
    job.rank()
    (top_candidate, _top_eval) = job.ranking[0]
    top_variant: PromptVariant = by_candidate[top_candidate.candidate_id].variant
    result = await apply_prompt_variant(
        top_variant, proposal=proposal, suite=suite,
        decider=decider_factory(top_variant), pacing=pacing,
        playbook=playbook, human_confirmed=confirmation is not None,
        history_repo=history_repo, perturbation=perturbation,
        registry=registry, policy=policy)

    if result.applied:
        job.mark_applied(top_candidate.candidate_id,
                         gate_report=result.gate_report,
                         confirmation=confirmation)
    job.close()
    return job, result
