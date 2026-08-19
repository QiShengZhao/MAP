"""engine/eval/judge.py：LLM Judge / Pairwise Judge（TASK 3B1-1/3B1-2）。

覆盖批次 3B1 计划 §3 的四条硬要求：
1. 硬项解耦——Judge 输出无论多离谱，``Score`` 三硬项不变（出口验收 #4）。
2. 自评守卫——judge 与被评模型同 model+version，构造期直接抛错。
3. Pairwise 位置偏差对消——双向一致 / 不一致两分支。
4. fake router 注入 + 方差计算。
"""
import json

import pytest

from agent.engine.contracts import ContractError, EvalCase, Expr, Score, Snapshot
from agent.engine.eval.judge import (
    JudgeModelTurn, JudgeRepeatedScore, JudgeResponseError, JudgeRubric,
    JudgeScore, LLMJudge, ModelIdentity, PairwiseJudge, PairwiseVerdict,
    RubricDimension, merge_soft_score,
)
from agent.engine.eval.runner import DecisionRecord

pytestmark = pytest.mark.asyncio


# --------------------------------------------------------------------- 夹具

def _snapshot() -> Snapshot:
    return Snapshot(signals={}, memory_hits=(), objective_id="obj1",
                    available_tools=("commerce.pricing.set",),
                    playbook_id="commerce.pricing.margin_recovery",
                    playbook_version=1, clock="2026-01-01T00:00:00Z")


def _case(case_id: str = "commerce.judge-case") -> EvalCase:
    return EvalCase(
        id=case_id, domain="commerce", input_snapshot=_snapshot(),
        assertions=(Expr.compile("price_cents >= cost_cents * 1.1"),),
        scoring="test.stub")


def _decision() -> DecisionRecord:
    return DecisionRecord(action="commerce.pricing.set",
                          params={"price_cents": 1200},
                          variables={"price_cents": 1200, "cost_cents": 1000},
                          cost_tokens=42)


def _rubric(*names: str) -> JudgeRubric:
    dims = tuple(RubricDimension(name=n, description=f"{n} 说明") for n in names)
    # 模板只引用 case_id——LLMJudge 与 PairwiseJudge 各自还会传入更多的
    # format 关键字（action/first_action/... 等），str.format 对模板里
    # 没引用到的多余关键字不报错，因此同一个模板两边都能用。
    return JudgeRubric(rubric_id="test.rubric", version=1,
                       prompt_template="case={case_id}",
                       dimensions=dims or (RubricDimension(
                           name="helpfulness", description="有没有用"),))


def _judge_model() -> ModelIdentity:
    return ModelIdentity(model="judge-model", version="v1")


def _subject_model() -> ModelIdentity:
    return ModelIdentity(model="subject-model", version="v1")


def _json_caller(payload: dict):
    async def caller(messages):
        return JudgeModelTurn(content=json.dumps(payload), cost_usd=0.001)
    return caller


def _sequence_caller(payloads: list[dict]):
    calls = {"n": 0}

    async def caller(messages):
        i = calls["n"]
        calls["n"] += 1
        return JudgeModelTurn(content=json.dumps(payloads[i]), cost_usd=0.0)
    return caller


# ------------------------------------------------------------- JudgeRubric

def test_rubric_rejects_duplicate_dimension_names():
    with pytest.raises(ContractError):
        JudgeRubric(rubric_id="r", version=1, prompt_template="x",
                   dimensions=(RubricDimension(name="a", description="d"),
                              RubricDimension(name="a", description="d2")))


def test_rubric_rejects_dimension_name_colliding_with_hard_score_field():
    """rubric 维度名不得占用 Score 硬项字段名——即便只是巧合，也在构造期
    拒绝，防止后续任何代码把这个名字误当成硬项在用。"""
    for hard_name in ("compliance", "approval_correct", "attribution_valid"):
        with pytest.raises(ContractError):
            JudgeRubric(rubric_id="r", version=1, prompt_template="x",
                       dimensions=(RubricDimension(
                           name=hard_name, description="d"),))


def test_rubric_rejects_non_positive_weight():
    with pytest.raises(ContractError):
        RubricDimension(name="a", description="d", weight=0)


def test_rubric_rejects_empty_dimensions():
    with pytest.raises(ContractError):
        JudgeRubric(rubric_id="r", version=1, prompt_template="x",
                   dimensions=())


def test_model_identity_rejects_empty_fields():
    with pytest.raises(ContractError):
        ModelIdentity(model="", version="v1")
    with pytest.raises(ContractError):
        ModelIdentity(model="m", version="")


# ------------------------------------------------------- suite 白名单灰度

def test_permits_suite_defaults_to_unrestricted_when_no_whitelist_given():
    judge = LLMJudge(rubric=_rubric(), judge_model=_judge_model(),
                     subject_model=_subject_model(), caller=_json_caller({}))
    assert judge.permits_suite("any.suite") is True


def test_permits_suite_restricts_to_configured_whitelist():
    judge = LLMJudge(rubric=_rubric(), judge_model=_judge_model(),
                     subject_model=_subject_model(), caller=_json_caller({}),
                     allowed_suites=frozenset({"commerce.enabled_suite"}))
    assert judge.permits_suite("commerce.enabled_suite") is True
    assert judge.permits_suite("commerce.other_suite") is False


def test_pairwise_permits_suite_restricts_to_configured_whitelist():
    judge = PairwiseJudge(
        rubric=_rubric(), judge_model=_judge_model(),
        candidate_a_model=ModelIdentity(model="cand-a", version="v1"),
        candidate_b_model=ModelIdentity(model="cand-b", version="v1"),
        caller=_json_caller({}),
        allowed_suites=frozenset({"commerce.enabled_suite"}))
    assert judge.permits_suite("commerce.enabled_suite") is True
    assert judge.permits_suite("commerce.other_suite") is False


# -------------------------------------------------------------- 自评守卫

def test_llm_judge_rejects_same_model_and_version_as_subject():
    same = ModelIdentity(model="x", version="v1")
    with pytest.raises(ContractError, match="self-evaluation"):
        LLMJudge(rubric=_rubric(), judge_model=same, subject_model=same,
                caller=_json_caller({}))


def test_llm_judge_allows_same_model_different_version():
    """同一个 model 换了 version 不算自评——模型正常升版后继续被同一个
    Judge 评测是允许的场景。"""
    judge = LLMJudge(
        rubric=_rubric(),
        judge_model=ModelIdentity(model="x", version="v2"),
        subject_model=ModelIdentity(model="x", version="v1"),
        caller=_json_caller({}))
    assert judge.judge_model.model == judge.subject_model.model
    assert judge.judge_model.version != judge.subject_model.version


def test_pairwise_judge_rejects_judge_equals_candidate_a():
    m = ModelIdentity(model="x", version="v1")
    with pytest.raises(ContractError, match="self-evaluation"):
        PairwiseJudge(rubric=_rubric(), judge_model=m,
                     candidate_a_model=m,
                     candidate_b_model=ModelIdentity(model="y", version="v1"),
                     caller=_json_caller({}))


def test_pairwise_judge_rejects_judge_equals_candidate_b():
    m = ModelIdentity(model="x", version="v1")
    with pytest.raises(ContractError, match="self-evaluation"):
        PairwiseJudge(rubric=_rubric(),
                     judge_model=m,
                     candidate_a_model=ModelIdentity(model="y", version="v1"),
                     candidate_b_model=m,
                     caller=_json_caller({}))


# -------------------------------------------------------- fake router 注入

async def test_llm_judge_score_parses_fake_router_response():
    rubric = _rubric("helpfulness", "clarity")
    caller = _json_caller({"helpfulness": 0.9, "clarity": 0.7,
                           "rationale": "reasonably good"})
    judge = LLMJudge(rubric=rubric, judge_model=_judge_model(),
                     subject_model=_subject_model(), caller=caller)
    result = await judge.score(_case(), _decision())
    assert isinstance(result, JudgeScore)
    assert result.dimension_scores == {"helpfulness": 0.9, "clarity": 0.7}
    assert result.rationale == "reasonably good"
    assert result.cost_usd == 0.001


async def test_llm_judge_score_extracts_json_from_prose_wrapped_response():
    async def caller(messages):
        return JudgeModelTurn(
            content='Sure, here is my score:\n'
                    '{"helpfulness": 0.5, "rationale": "ok"}\nThanks!')
    judge = LLMJudge(rubric=_rubric("helpfulness"), judge_model=_judge_model(),
                     subject_model=_subject_model(), caller=caller)
    result = await judge.score(_case(), _decision())
    assert result.dimension_scores == {"helpfulness": 0.5}


async def test_llm_judge_score_raises_on_missing_dimension():
    caller = _json_caller({"rationale": "no scores here"})
    judge = LLMJudge(rubric=_rubric("helpfulness"), judge_model=_judge_model(),
                     subject_model=_subject_model(), caller=caller)
    with pytest.raises(JudgeResponseError, match="missing dimension"):
        await judge.score(_case(), _decision())


async def test_llm_judge_score_raises_on_unparseable_response():
    async def caller(messages):
        return JudgeModelTurn(content="not json at all, sorry")
    judge = LLMJudge(rubric=_rubric("helpfulness"), judge_model=_judge_model(),
                     subject_model=_subject_model(), caller=caller)
    with pytest.raises(JudgeResponseError):
        await judge.score(_case(), _decision())


# ----------------------------------------------------------------- 方差

async def test_llm_judge_score_repeated_exposes_variance_as_readable_attribute():
    payloads = [{"helpfulness": 1.0, "rationale": "a"},
               {"helpfulness": 0.0, "rationale": "b"},
               {"helpfulness": 1.0, "rationale": "c"},
               {"helpfulness": 0.0, "rationale": "d"}]
    judge = LLMJudge(rubric=_rubric("helpfulness"), judge_model=_judge_model(),
                     subject_model=_subject_model(),
                     caller=_sequence_caller(payloads))
    repeated = await judge.score_repeated(_case(), _decision(), n_repeats=4)
    assert isinstance(repeated, JudgeRepeatedScore)
    assert len(repeated.scores) == 4
    assert repeated.mean == 0.5
    # 交替 1.0/0.0，总体标准差 = 0.5——与 runner.py 的方差口径（总体标准差）
    # 保持一致，可直接喂 EvalSuite.variance_ceiling。
    assert repeated.variance == pytest.approx(0.5)


async def test_llm_judge_score_repeated_zero_variance_when_stable():
    payloads = [{"helpfulness": 0.8, "rationale": "x"}] * 3
    judge = LLMJudge(rubric=_rubric("helpfulness"), judge_model=_judge_model(),
                     subject_model=_subject_model(),
                     caller=_sequence_caller(payloads))
    repeated = await judge.score_repeated(_case(), _decision(), n_repeats=3)
    assert repeated.variance == pytest.approx(0.0)
    assert repeated.mean == pytest.approx(0.8)


async def test_score_repeated_rejects_non_positive_n_repeats():
    judge = LLMJudge(rubric=_rubric("helpfulness"), judge_model=_judge_model(),
                     subject_model=_subject_model(), caller=_json_caller({}))
    with pytest.raises(ContractError):
        await judge.score_repeated(_case(), _decision(), n_repeats=0)


# ---------------------------------------------------- 硬项解耦（出口验收 #4）

def _hard_score() -> Score:
    return Score(compliance=True, approval_correct=True,
                attribution_valid=True, self_consistency=0.1,
                action_efficiency=0.1, historical_agreement=0.1)


def test_merge_soft_score_leaves_hard_items_untouched_no_matter_how_extreme():
    """Judge 打分无论多离谱（负数、超大值），三硬项必须原样不变。"""
    base = _hard_score()
    outrageous = JudgeScore(case_id="c", dimension_scores={
        "helpfulness": 999999.0, "clarity": -50.0})
    merged = merge_soft_score(base, outrageous, mapping={
        "helpfulness": "self_consistency", "clarity": "action_efficiency"})
    assert merged.compliance == base.compliance is True
    assert merged.approval_correct == base.approval_correct is True
    assert merged.attribution_valid == base.attribution_valid is True
    # 软项确实被换成了 Judge 给出的（离谱的）值——证明 merge 真的生效了，
    # 不是因为函数整体什么都没做才让硬项看起来没变。
    assert merged.self_consistency == 999999.0
    assert merged.action_efficiency == -50.0


def test_merge_soft_score_even_hard_field_named_dimension_cannot_leak_through():
    """即便维度名字面上就叫 'compliance'（rubric 层已经拦过这种情况，这里
    再从 merge 侧独立验证一遍纵深防御），只要 mapping 没有把它路由到硬项
    字段名，就不会有任何路径能改到硬项。"""
    base = _hard_score()
    judge_score = JudgeScore(case_id="c", dimension_scores={
        "compliance": 0.0, "helpfulness": 0.9})
    merged = merge_soft_score(base, judge_score,
                              mapping={"helpfulness": "self_consistency"})
    assert merged.compliance is True  # 未被 "compliance" 维度值污染
    assert merged.self_consistency == 0.9


def test_merge_soft_score_rejects_mapping_target_that_is_a_hard_field():
    base = _hard_score()
    judge_score = JudgeScore(case_id="c", dimension_scores={"x": 1.0})
    with pytest.raises(ContractError):
        merge_soft_score(base, judge_score, mapping={"x": "compliance"})
    with pytest.raises(ContractError):
        merge_soft_score(base, judge_score, mapping={"x": "approval_correct"})
    with pytest.raises(ContractError):
        merge_soft_score(base, judge_score, mapping={"x": "attribution_valid"})


def test_merge_soft_score_rejects_unknown_mapping_target():
    base = _hard_score()
    judge_score = JudgeScore(case_id="c", dimension_scores={"x": 1.0})
    with pytest.raises(ContractError):
        merge_soft_score(base, judge_score, mapping={"x": "not_a_real_field"})


# ------------------------------------------------------------- PairwiseJudge

def _pairwise(caller) -> PairwiseJudge:
    return PairwiseJudge(
        rubric=_rubric("helpfulness"), judge_model=_judge_model(),
        candidate_a_model=ModelIdentity(model="cand-a", version="v1"),
        candidate_b_model=ModelIdentity(model="cand-b", version="v1"),
        caller=caller)


async def test_pairwise_judge_consistent_a_wins_both_directions():
    # 正向（A 在前）判 first 赢 -> A；反向（B 在前）判 second 赢 -> A。
    # 两次归一化后都指向 A，一致。
    caller = _sequence_caller([
        {"winner": "first", "rationale": "A更好"},
        {"winner": "second", "rationale": "A更好"},
    ])
    judge = _pairwise(caller)
    verdict = await judge.judge(_case(), _decision(), _decision())
    assert isinstance(verdict, PairwiseVerdict)
    assert verdict.winner == "a"
    assert verdict.consistent is True


async def test_pairwise_judge_consistent_tie_both_directions():
    caller = _sequence_caller([
        {"winner": "tie", "rationale": "差不多"},
        {"winner": "tie", "rationale": "差不多"},
    ])
    judge = _pairwise(caller)
    verdict = await judge.judge(_case(), _decision(), _decision())
    assert verdict.winner == "tie"
    assert verdict.consistent is True


async def test_pairwise_judge_inconsistent_when_directions_disagree():
    """正向判 first(A) 赢，反向也判 first(B) 赢——归一化后一个说 A 一个说
    B，位置偏差信号，必须显式输出 inconsistent，不能静默取第一次的 A。"""
    caller = _sequence_caller([
        {"winner": "first", "rationale": "第一个更好"},
        {"winner": "first", "rationale": "第一个更好"},
    ])
    judge = _pairwise(caller)
    verdict = await judge.judge(_case(), _decision(), _decision())
    assert verdict.winner == "inconsistent"
    assert verdict.consistent is False
    # 双向的原始判定痕迹都要保留，方便复核到底哪不一致
    assert verdict.forward_position_winner == "first"
    assert verdict.backward_position_winner == "first"


async def test_pairwise_judge_rejects_invalid_winner_value():
    caller = _json_caller({"winner": "banana", "rationale": "?"})
    judge = _pairwise(caller)
    with pytest.raises(JudgeResponseError):
        await judge.judge(_case(), _decision(), _decision())
