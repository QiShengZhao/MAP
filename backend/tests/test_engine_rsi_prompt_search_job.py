"""engine/rsi/prompt_search_job.py：L-B 变体生成接真实 LLM 的统一 Job
（3C1-1，新 Job kind，参照 optimization_adapters 先例但独立成模块）。

全链路（端口注入的假 LLM）：生成 N 变体 → Eval 打分（include_held_out=
False，RSI 迭代不可见 held-out）→ 排名 → 人审确认 → 经 text_path 窄通路
apply（pacing/L-X/人审/gate_change 一道不减）→ apply 留痕（gate 批文 +
HumanConfirmation 三要素）。

失败面：变体数上限超出=拒绝生成（LLM 一次都不调）；生成失败的候选记
failed 带原因不静默丢弃；人审缺失仍被 text_path 拦截（既有语义回归）；
gate 红是正当结局走返回值。
"""
from datetime import datetime

import pytest

from agent.engine.contracts import (CandidateAction, ContractError, EvalCase,
                                  EvalSuite, ExpectedEffect, Expr, Playbook,
                                  Snapshot, Trigger)
from agent.engine.eval import scoring as scoring_registry
from agent.engine.eval.runner import DecisionRecord
from agent.engine.rsi.guard import (ProtectedResource, RSIChangeKind,
                                  RSIPermissionError, RSIProposal)
from agent.engine.rsi.levels import SelfImproveLevel
from agent.engine.rsi.optimization_job import HumanConfirmation, JobStatus
from agent.engine.rsi.pacing import PacingContext, PacingPolicy
from agent.engine.rsi.prompt_search_job import (PROMPT_SEARCH_JOB_KIND,
                                              run_prompt_search_job)
from agent.engine.rsi.text_path import PromptVariant
from agent.engine.rsi.variant_generation import (LLMVariantGenerator,
                                               MetaPrompt, VariantBudget,
                                               VariantBudgetExceeded,
                                               VariantModelTurn)

# ------------------------------------------------------------------ 夹具


def _pacing() -> PacingContext:
    return PacingContext(policy=PacingPolicy(weekly_cap=10),
                         now=datetime(2026, 1, 1), env="sim")


def _playbook() -> Playbook:
    return Playbook(
        id="alpha.play.one", version=1, domain="alpha",
        trigger=Trigger.of("alpha.metric.rate", "rate >= 0.3"),
        activation_lag="0s", observation_window="7d", attribution="holdout",
        candidate_actions=(CandidateAction(tool="alpha.thing.adjust"),),
        expected_effect=ExpectedEffect(signal="alpha.metric.gain",
                                       direction="up", min_delta=1.0))


def _suite() -> EvalSuite:
    scoring_registry.register(
        "alpha.psearch.scoring", lambda case, d: {"self_consistency": 1.0,
                                                  "action_efficiency": 1.0})
    case = EvalCase(
        id="alpha.psearch.case.one", domain="alpha",
        input_snapshot=Snapshot(signals={}, memory_hits=(),
                                objective_id="alpha.obj",
                                available_tools=("alpha.thing.adjust",),
                                playbook_id="alpha.play.one",
                                playbook_version=1, clock="2026-01-01"),
        assertions=(Expr.compile("value <= 1"),),
        scoring="alpha.psearch.scoring", n_repeats=1)
    return EvalSuite(id="alpha.psearch.suite", cases=(case,),
                     baseline_score=0.5, held_out_ratio=0.0)


def _base() -> PromptVariant:
    return PromptVariant(prompt_id="alpha.prompt.one", version=1,
                         parent_version=0, text="base wording v1")


def _proposal() -> RSIProposal:
    return RSIProposal(level=SelfImproveLevel.L_B.value, resource=None,
                       change_kind=RSIChangeKind.NEUTRAL,
                       description="search better wording")


def _meta() -> MetaPrompt:
    return MetaPrompt(meta_prompt_id="alpha.meta.rewrite", version=2,
                      template="improve: {base_prompt}")


def _confirmation() -> HumanConfirmation:
    return HumanConfirmation(confirmed_by="ops@example.com",
                             confirmed_at="2026-08-17T10:00:00+00:00",
                             actor_role="tenant_admin")


def _decider_factory(variant: PromptVariant):
    """把变体文本语义编码进 decider：文本含 "good" 判 pass，否则 fail。"""
    value = 0 if "good" in variant.text else 999

    async def decider(snapshot):
        return DecisionRecord(action="alpha.thing.adjust",
                              variables={"value": value})
    return decider


class _FakeCaller:
    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    async def __call__(self, messages):
        self.calls.append(messages)
        return VariantModelTurn(content=self.script.pop(0), cost_usd=0.001)


def _generator(script) -> LLMVariantGenerator:
    return LLMVariantGenerator(caller=_FakeCaller(script), meta_prompt=_meta())


async def _run(generator, *, n=2, budget_cap=5, confirmation="default",
               suite=None):
    return await run_prompt_search_job(
        job_id="job-psearch-1", base=_base(), n_variants=n,
        generator=generator, budget=VariantBudget(max_variants_per_job=budget_cap),
        proposal=_proposal(), suite=suite if suite is not None else _suite(),
        decider_factory=_decider_factory, pacing=_pacing(),
        playbook=_playbook(),
        confirmation=_confirmation() if confirmation == "default"
        else confirmation)


# ------------------------------------------------------------- 全链路绿闸


async def test_full_chain_generate_score_rank_confirm_apply():
    job, result = await _run(_generator(
        ['{"text": "good wording a"}', '{"text": "plain wording b"}']))

    assert job.kind == PROMPT_SEARCH_JOB_KIND
    assert job.status is JobStatus.CLOSED
    assert result is not None and result.applied is True
    assert result.reason == "applied"
    assert result.rollback_to_version == 1
    assert result.variant.text == "good wording a"

    # 排名：good（pass_rate 1.0）在前，plain（0.0）在后
    ranking = job.ranking
    assert len(ranking) == 2
    (top, top_eval), (second, second_eval) = ranking
    assert "gen-1" in top.candidate_id
    assert top_eval.score == 1.0 and second_eval.score == 0.0

    # apply 留痕：gate 批文 + 人审三要素，只有 top 被 apply
    record = job.applied_record(top.candidate_id)
    assert record is not None
    assert record.gate_report is result.gate_report
    assert record.gate_report.approved is True
    assert record.confirmation.confirmed_by == "ops@example.com"
    assert record.confirmation.actor_role == "tenant_admin"
    assert job.applied_record(second.candidate_id) is None


async def test_meta_prompt_version_lands_in_candidate_lineage():
    job, _ = await _run(_generator(
        ['{"text": "good wording a"}', '{"text": "plain wording b"}']))
    for candidate in job.candidates:
        provenance = candidate.payload["provenance"]
        assert provenance["meta_prompt_tag"] == _meta().version_tag
        assert provenance["generator_kind"] == "llm"


# --------------------------------------------------------------- 预算熔断


async def test_over_budget_refuses_before_any_llm_call():
    caller = _FakeCaller(['{"text": "never used"}'] * 9)
    generator = LLMVariantGenerator(caller=caller, meta_prompt=_meta())
    with pytest.raises(VariantBudgetExceeded):
        await _run(generator, n=6, budget_cap=5)
    assert caller.calls == []  # 拒绝生成，不是生成后截断


# ----------------------------------------------------- 生成失败不静默丢弃


async def test_generation_failures_become_failed_candidates_with_reason():
    job, result = await _run(_generator(
        ['{"text": "good wording a"}', "not json at all"]))

    assert result is not None and result.applied is True
    assert len(job.candidates) == 2
    failed = [c for c in job.candidates
              if job.failure_of(c.candidate_id) is not None]
    assert len(failed) == 1
    reason = job.failure_of(failed[0].candidate_id)
    assert "JSON" in reason
    assert failed[0].payload["generation_failure"] == reason


async def test_all_generations_failed_job_closes_without_apply():
    job, result = await _run(_generator(["garbage one", "garbage two"]))
    assert result is None
    assert job.status is JobStatus.CLOSED
    assert job.ranking is None
    assert all(job.failure_of(c.candidate_id) for c in job.candidates)


# ------------------------------------------------------- 打分失败显式记录


async def test_decider_error_recorded_as_candidate_failure():
    def factory(variant: PromptVariant):
        if "boom" in variant.text:
            async def exploding(snapshot):
                raise RuntimeError("decider exploded")
            return exploding
        return _decider_factory(variant)

    job, result = await run_prompt_search_job(
        job_id="job-psearch-2", base=_base(), n_variants=2,
        generator=_generator(
            ['{"text": "good wording a"}', '{"text": "boom wording b"}']),
        budget=VariantBudget(max_variants_per_job=5),
        proposal=_proposal(), suite=_suite(), decider_factory=factory,
        pacing=_pacing(), playbook=_playbook(), confirmation=_confirmation())

    assert result is not None and result.applied is True
    failed = [c for c in job.candidates
              if job.failure_of(c.candidate_id) is not None]
    assert len(failed) == 1
    assert "decider exploded" in job.failure_of(failed[0].candidate_id)


# ----------------------------------------------- 既有门禁语义回归（不减）


async def test_missing_human_confirmation_still_blocked_by_text_path():
    with pytest.raises(RSIPermissionError, match="human"):
        await _run(_generator(
            ['{"text": "good wording a"}', '{"text": "plain wording b"}']),
            confirmation=None)


async def test_lx_protected_resource_still_raises():
    with pytest.raises(RSIPermissionError, match="protected resource"):
        await run_prompt_search_job(
            job_id="job-psearch-3", base=_base(), n_variants=1,
            generator=_generator(['{"text": "good wording a"}']),
            budget=VariantBudget(max_variants_per_job=5),
            proposal=RSIProposal(
                level=SelfImproveLevel.L_B.value,
                resource=ProtectedResource.EVAL_GATE_THRESHOLD,
                change_kind=RSIChangeKind.NEUTRAL,
                description="touch protected"),
            suite=_suite(), decider_factory=_decider_factory,
            pacing=_pacing(), playbook=_playbook(),
            confirmation=_confirmation())


async def test_red_gate_at_apply_is_a_result_not_an_exception():
    # 两个变体都不含 "good"：打分 0.0 仍可排名，但 gate_change 判红
    job, result = await _run(_generator(
        ['{"text": "plain wording a"}', '{"text": "plain wording b"}']))
    assert result is not None
    assert result.applied is False
    assert result.reason == "eval_gate_failed"
    assert job.status is JobStatus.CLOSED
    assert all(job.applied_record(c.candidate_id) is None
               for c in job.candidates)


# --------------------------------------------------------------- 构造校验


async def test_generator_lineage_mismatch_is_rejected():
    class _RogueGenerator:
        async def generate(self, base, n):
            from agent.engine.rsi.variant_generation import (
                GeneratedVariant, VariantGenerationOutcome, VariantProvenance)
            stranger = PromptVariant(prompt_id="alpha.prompt.other",
                                     version=2, parent_version=1, text="x")
            return VariantGenerationOutcome(
                base=base,
                variants=(GeneratedVariant(
                    slot_id="gen-1", variant=stranger,
                    provenance=VariantProvenance(generator_kind="static",
                                                 meta_prompt_tag="")),),
                failures=())

    with pytest.raises(ContractError, match="lineage"):
        await _run(_RogueGenerator(), n=1)
