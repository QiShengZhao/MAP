"""Judge 模型注册（TASK 3B1-3，docs/phase3/batch3B-plan.md §3）。

把一份 Judge 配置（model + version + rubric 引用）登记为
``app.domain.eval_models.EvalRegistryEvaluator`` 的一行（``kind="llm_judge"``
/``"pairwise_judge"``）——``EvalRegistryEvaluator`` 的 ``config`` 列本身是
"留给具体评测器的不透明配置"（见该类 docstring），这个模块负责把
``agent.engine.eval.judge.JudgeRubric``/``ModelIdentity`` 这两个引擎侧值对象
序列化成那份配置该长的样子；engine 侧不 import 持久化层（``judge.py``
模块 docstring 已经说明这条边界），反过来才成立——本模块 import
``agent.engine.eval.judge`` 只取值对象的字段，不反向依赖任何 engine 内部
状态。

**换 judge 模型 = 新版本，不原地改**（批次风险表原话：「Judge 分数漂移
污染基线」的缓解手段之一）：``register_llm_judge``/``register_pairwise_judge``
每次调用都通过 ``eval_registry_repo.create_evaluator_version`` 落一行新
版本——该函数本身就是 append-only（见其文档），这里不做"配置没变就跳过"
式的去重，调用方（比如换 rubric 内容、换 judge 模型）每次调用天然产生
一行新纪录，旧纪录原样保留，供已经引用旧版本的历史 ``EvalRegistryResult``
继续追溯，不会被这里的调用悄悄改写。
"""
from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from agent.domain.eval_models import EvalRegistryEvaluator, EvalRegistryError
from agent.engine.eval.judge import JudgeRubric, ModelIdentity
from agent.governance import eval_registry_repo as repo

_LLM_JUDGE = "llm_judge"
_PAIRWISE_JUDGE = "pairwise_judge"
_JUDGE_KINDS: frozenset[str] = frozenset({_LLM_JUDGE, _PAIRWISE_JUDGE})


def _rubric_config(rubric: JudgeRubric) -> dict:
    return {
        "rubric_id": rubric.rubric_id,
        "rubric_version": rubric.version,
        "prompt_template": rubric.prompt_template,
        "dimensions": [
            {"name": d.name, "description": d.description, "weight": d.weight}
            for d in rubric.dimensions],
    }


def _identity_config(identity: ModelIdentity) -> dict:
    return {"model": identity.model, "version": identity.version}


async def register_llm_judge(
        session: AsyncSession, *, evaluator_key: str, rubric: JudgeRubric,
        judge_model: ModelIdentity, subject_model: ModelIdentity,
        tenant_id: str = "", description: str = "") -> EvalRegistryEvaluator:
    """登记一份单候选 LLM Judge 配置（对应 ``agent.engine.eval.judge.
    LLMJudge`` 的构造参数）为一行新的 ``EvalRegistryEvaluator``
    （``kind="llm_judge"``）。

    ``subject_model`` 一并落进 config——不是判定用（自评守卫在
    ``LLMJudge.__post_init__`` 已经做了，这里不重复判定），是让这一行
    历史记录本身可追溯"当时这个 judge 版本评的是哪个被评模型"，脱离
    调用现场之后仍然可读。
    """
    config = {
        "judge_model": _identity_config(judge_model),
        "subject_model": _identity_config(subject_model),
        **_rubric_config(rubric),
    }
    return await repo.create_evaluator_version(
        session, evaluator_key=evaluator_key, kind=_LLM_JUDGE,
        config=config, tenant_id=tenant_id, description=description)


async def register_pairwise_judge(
        session: AsyncSession, *, evaluator_key: str, rubric: JudgeRubric,
        judge_model: ModelIdentity, candidate_a_model: ModelIdentity,
        candidate_b_model: ModelIdentity, tenant_id: str = "",
        description: str = "") -> EvalRegistryEvaluator:
    """登记一份 Pairwise Judge 配置（对应 ``agent.engine.eval.judge.
    PairwiseJudge`` 的构造参数）为一行新的 ``EvalRegistryEvaluator``
    （``kind="pairwise_judge"``）。
    """
    config = {
        "judge_model": _identity_config(judge_model),
        "candidate_a_model": _identity_config(candidate_a_model),
        "candidate_b_model": _identity_config(candidate_b_model),
        **_rubric_config(rubric),
    }
    return await repo.create_evaluator_version(
        session, evaluator_key=evaluator_key, kind=_PAIRWISE_JUDGE,
        config=config, tenant_id=tenant_id, description=description)


def evaluator_kind_for(row: EvalRegistryEvaluator) -> str:
    """校验一行是不是 Judge 类 evaluator——供调用方在把 config 反序列化
    回 ``JudgeRubric``/``ModelIdentity`` 之前先确认这行确实是本模块登记
    的两种 kind 之一，不是把非 Judge 行（比如 ``layer_b_scoring``）当
    Judge 配置误读。
    """
    if row.kind not in _JUDGE_KINDS:
        raise EvalRegistryError(
            f"evaluator {row.evaluator_key!r} v{row.version} has kind "
            f"{row.kind!r}, not a judge kind {sorted(_JUDGE_KINDS)}")
    return row.kind
