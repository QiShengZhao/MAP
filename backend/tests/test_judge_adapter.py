"""``app.runtime.judge_adapter``（TASK 3B1-3）。

覆盖任务字面要求的四条：
1. 网络/超时/限流类异常经 model_router 翻译为 ``JudgeCallError``，不静默吞
   （不返回一个假的空 ``JudgeModelTurn``）。
2. token 用量落 ``UsageRecord``，``detail.purpose == "judge"`` 可查询区分。
3. Judge 注册 helper 的升版语义——改 rubric 生成新行，旧行不变。
4. 默认旗标（``EVAL_LLM_JUDGE_SUITES == "[]"``）下 judge 不被调用；白名单
   命中才调用。
"""
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from thor.domain.eval_models import EvalRegistryEvaluator
from thor.domain.models import UsageRecord
from thor.engine.eval.judge import (JudgeRubric, LLMJudge, ModelIdentity,
                                   RubricDimension)
from thor_platform import db as db_mod
from thor.intelligence.eval_registry import judge_registration as jreg
from thor.llm_runtime.judge_adapter import (JudgeCallError, ModelRouterJudgeCaller,
                                       judge_enabled_for_suite,
                                       parse_allowed_suites,
                                       resolve_allowed_suites)
from thor.llm_runtime.model_router import AllProvidersFailed

pytestmark = pytest.mark.asyncio

TENANT = "tenant-judge-adapter"


def _rubric(rubric_id="commerce.judge", version=1, prompt="rate {case_id}"):
    return JudgeRubric(
        rubric_id=rubric_id, version=version, prompt_template=prompt,
        dimensions=(RubricDimension(name="helpfulness", description="d"),))


class _FakeRouter:
    """``ModelRouter.chat`` 的测试替身——不碰真实网络/redis。"""

    def __init__(self, *, raises=None, result=None):
        self.raises = raises
        self.result = result
        self.calls = []

    async def chat(self, model, messages, tools=None, tenant_id=None,
                   **_kw):
        self.calls.append({"model": model, "messages": messages,
                           "tenant_id": tenant_id})
        if self.raises is not None:
            raise self.raises
        return self.result


def _result(content='{"helpfulness": 0.9, "rationale": "ok"}',
           prompt=100, completion=20, cost=0.0005):
    return SimpleNamespace(content=content,
                           usage={"prompt": prompt, "completion": completion},
                           cost_usd=cost)


# ------------------------------------------------- 1. 失败翻译（不静默吞）

async def test_all_providers_failed_is_translated_to_judge_call_error():
    router = _FakeRouter(raises=AllProvidersFailed(
        "openai-default: TimeoutError: timed out"))
    caller = ModelRouterJudgeCaller("judge-model", router=router)

    with pytest.raises(JudgeCallError) as exc_info:
        await caller(({"role": "user", "content": "rate this"},))

    # 原始失败原因（超时/限流/网络）必须留痕在翻译后的异常信息里，不是
    # 被替换成一句无信息量的通用提示，方便排查是哪种失败。
    assert "TimeoutError" in str(exc_info.value)
    assert "judge-model" in str(exc_info.value)


async def test_successful_call_returns_content_not_swallowed():
    router = _FakeRouter(result=_result())
    caller = ModelRouterJudgeCaller("judge-model", tenant_id=TENANT,
                                    router=router)

    turn = await caller(({"role": "user", "content": "rate this"},))

    assert turn.content == _result().content
    assert turn.cost_usd == pytest.approx(0.0005)
    assert router.calls[0]["model"] == "judge-model"


# ---------------------------------------------------- 2. purpose=judge 落库

@pytest.fixture
async def platform_db(db_engine, monkeypatch):
    """把平台会话指向测试库（与 test_erp_ai_usage.py 同一手法：
    ``_record_judge_usage`` 自开 PLATFORM 会话，不接收调用方 session）。
    """
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    monkeypatch.setattr(db_mod, "SessionLocal", factory)
    async with factory() as s:
        yield s


async def test_judge_usage_is_tagged_with_purpose(platform_db):
    router = _FakeRouter(result=_result(prompt=900, completion=180))
    caller = ModelRouterJudgeCaller("judge-model", tenant_id=TENANT,
                                    router=router)

    await caller(({"role": "user", "content": "rate this"},))

    row = await platform_db.scalar(select(UsageRecord).where(
        UsageRecord.tenant_id == TENANT))
    assert row is not None, "judge 用量没落库 → 无法做成本核算"
    assert row.kind == "tokens"
    assert row.quantity == 1080
    assert row.detail["purpose"] == "judge", \
        "purpose=judge 必须可查询区分，否则 judge 成本无法单列监控"
    assert row.detail["by_model"] == {"judge-model": 1080}


async def test_zero_token_judge_calls_are_not_recorded(platform_db):
    router = _FakeRouter(result=_result(prompt=0, completion=0))
    caller = ModelRouterJudgeCaller("judge-model", tenant_id=TENANT,
                                    router=router)

    await caller(({"role": "user", "content": "rate this"},))

    rows = (await platform_db.scalars(select(UsageRecord).where(
        UsageRecord.tenant_id == TENANT))).all()
    assert rows == []


async def test_usage_recording_never_breaks_a_successful_judge_call(
        monkeypatch):
    """计量是旁路：写不进去也不能把已经成功的 judge 调用变成失败。"""
    def _boom(*_a, **_kw):
        raise RuntimeError("db gone")

    monkeypatch.setattr(db_mod, "session_maker", _boom)
    router = _FakeRouter(result=_result())
    caller = ModelRouterJudgeCaller("judge-model", tenant_id=TENANT,
                                    router=router)

    turn = await caller(({"role": "user", "content": "rate this"},))
    assert turn.content  # 不抛即通过


# --------------------------------------------------- 3. 注册 helper 升版语义

async def test_register_llm_judge_bumps_version_and_keeps_old_row(
        db_session):
    judge_model = ModelIdentity(model="judge-a", version="v1")
    subject_model = ModelIdentity(model="subject-a", version="v1")

    v1 = await jreg.register_llm_judge(
        db_session, evaluator_key="commerce.judge.pricing",
        rubric=_rubric(version=1), judge_model=judge_model,
        subject_model=subject_model, tenant_id=TENANT)

    # 改 rubric（版本 2）——helper 强制升版，不原地改旧行。
    v2 = await jreg.register_llm_judge(
        db_session, evaluator_key="commerce.judge.pricing",
        rubric=_rubric(version=2), judge_model=judge_model,
        subject_model=subject_model, tenant_id=TENANT)

    assert v1.id != v2.id
    assert v2.version == v1.version + 1

    # 旧行必须原样保留、内容不变——不能被后续调用悄悄改写。
    reloaded_v1 = await db_session.get(EvalRegistryEvaluator, v1.id)
    assert reloaded_v1.config["rubric_version"] == 1
    assert v2.config["rubric_version"] == 2
    assert reloaded_v1.kind == "llm_judge"


async def test_register_llm_judge_new_judge_model_is_new_version(
        db_session):
    """换 judge 模型 = 新版本（批次风险表原话），不是覆盖旧配置。"""
    subject_model = ModelIdentity(model="subject-a", version="v1")

    v1 = await jreg.register_llm_judge(
        db_session, evaluator_key="commerce.judge.pricing2",
        rubric=_rubric(), judge_model=ModelIdentity("judge-a", "v1"),
        subject_model=subject_model, tenant_id=TENANT)
    v2 = await jreg.register_llm_judge(
        db_session, evaluator_key="commerce.judge.pricing2",
        rubric=_rubric(), judge_model=ModelIdentity("judge-b", "v1"),
        subject_model=subject_model, tenant_id=TENANT)

    assert v2.version == v1.version + 1
    assert v1.config["judge_model"] == {"model": "judge-a", "version": "v1"}
    assert v2.config["judge_model"] == {"model": "judge-b", "version": "v1"}


async def test_register_pairwise_judge_kind_and_versioning(db_session):
    v1 = await jreg.register_pairwise_judge(
        db_session, evaluator_key="commerce.judge.pairwise",
        rubric=_rubric(), judge_model=ModelIdentity("judge-a", "v1"),
        candidate_a_model=ModelIdentity("cand-a", "v1"),
        candidate_b_model=ModelIdentity("cand-b", "v1"), tenant_id=TENANT)

    assert v1.kind == "pairwise_judge"
    assert v1.version == 1
    assert jreg.evaluator_kind_for(v1) == "pairwise_judge"


# --------------------------------------------- 4. 默认旗标下不调用 / 白名单命中才调用

def test_default_config_disables_judge_for_any_suite():
    assert parse_allowed_suites("[]") == frozenset()
    assert judge_enabled_for_suite(
        "commerce.pricing", raw_config="[]") is False
    assert judge_enabled_for_suite(
        "any.suite.whatsoever", raw_config="[]") is False


def test_malformed_config_is_treated_as_disabled():
    assert judge_enabled_for_suite("commerce.pricing",
                                   raw_config="not json") is False
    assert judge_enabled_for_suite("commerce.pricing",
                                   raw_config='{"not": "a list"}') is False
    assert judge_enabled_for_suite("commerce.pricing",
                                   raw_config="") is False


def test_whitelist_hit_enables_judge_only_for_listed_suites():
    raw = '["commerce.pricing"]'
    assert judge_enabled_for_suite("commerce.pricing", raw_config=raw) is True
    assert judge_enabled_for_suite("seo.ranking", raw_config=raw) is False


def test_resolved_allowed_suites_feed_engine_side_judge_construction():
    """解析结果原样传给 ``LLMJudge.allowed_suites``——机制层"空=不限制"
    语义不被本旗标改动：非空白名单接进去后，只有命中的 suite 才放行。
    """
    allowed = resolve_allowed_suites('["commerce.pricing"]')
    judge = LLMJudge(
        rubric=_rubric(), judge_model=ModelIdentity("judge-a", "v1"),
        subject_model=ModelIdentity("subject-a", "v1"),
        caller=ModelRouterJudgeCaller("judge-a", router=_FakeRouter()),
        allowed_suites=allowed)

    assert judge.permits_suite("commerce.pricing") is True
    assert judge.permits_suite("seo.ranking") is False


def test_empty_allowed_suites_still_means_unrestricted_at_engine_layer():
    """引擎侧机制语义不动：单独构造 Judge 时不传白名单（空 frozenset）
    仍然是"不限制"——这条不因为本任务加了服务层策略判断就改变。
    """
    judge = LLMJudge(
        rubric=_rubric(), judge_model=ModelIdentity("judge-a", "v1"),
        subject_model=ModelIdentity("subject-a", "v1"),
        caller=ModelRouterJudgeCaller("judge-a", router=_FakeRouter()))

    assert judge.permits_suite("anything") is True
