"""Reward Consistency Test + expr↔terms 一致性契约（三期批次 3B3-3，
docs/phase3/batch3B-plan.md §5）。

覆盖交付物 #2 要求的四条：

1. 同 ``RewardVersion`` 同输入同输出——3B3-2（``test_reward_compute.py``）
   已经证明 ``compute_reward`` 本身的确定性，这里把它升为独立的
   **契约级**测试并显式覆盖首个模板（``build_default_composite_template``）
   ，同时加一层「跨进程稳定性」的最佳可测近似：结果只应该依赖字段值，
   不依赖对象身份（同一版本从两个互不相干的 ``RewardSpec`` 实例读出，
   逐字段相等）。
2. 改版无人审被拦——已由 ``test_reward_registry.py::
   test_apply_without_credential_is_rejected`` 覆盖，本文件不重写，只用
   一个「专属覆盖仍在场」的钉子断言防止它被误删/削弱（同
   ``test_engine_purity.py`` 对 #5/#6 两条不变量的处理方式）。
3. ``objective_expr``↔``terms`` 不一致被拒——3B3-3 本任务新增的
   ``validate_expr_terms_consistency`` 校验（``app.domain.reward_models``）
   的独立契约测试，覆盖纯函数级与 ``apply_reward_update`` 落库路径两层。
4. 漂移模板（改 ``objective_expr`` 不改 ``terms``，或反过来）被拒——典型
   的人工手滑场景，与#3 用不同案例分别覆盖。

规范化比对规则（供报告引用，权威定义在
``app.domain.reward_models.validate_expr_terms_consistency`` 模块级注释）：
只从 ``terms`` 单向重构表达文本，按 ``terms`` 原始顺序拼接；
``weight == 1.0`` 的项省略 ``*weight`` 后缀；重构结果与 ``objective_expr``
各自去空白 + 转小写后逐字符比较；数值字面量的格式差异（如 ``0.20`` 与
``0.2``）算作漂移，不做数值语义等价折算。
"""
from __future__ import annotations

import pathlib
from datetime import datetime

import pytest

from thor.domain.reward_models import (DEFAULT_COMPOSITE_OBJECTIVE_EXPR,
                                      DEFAULT_COMPOSITE_TERMS,
                                      RewardApprovalCredential,
                                      RewardRegistryError,
                                      build_default_composite_template,
                                      reconstruct_expr_from_terms,
                                      validate_expr_terms_consistency)
from thor.governance import reward_repo as repo
from thor.intelligence.reward.compute import compute_reward

pytestmark = pytest.mark.asyncio

TENANT = "tenant-reward-consistency"
_TESTS_DIR = pathlib.Path(__file__).resolve().parent

# 同 test_reward_compute.py 的六项齐全信号集（plan.md §9.3 公式，两个来源）。
_EVAL_RESULT_FIELDS = dict(
    correctness=0.9, business_value=0.6, user_satisfaction=0.8, safety=1.0)
_OUTCOME_FIELDS = dict(normalized_cost_penalty=0.2, latency_penalty=0.05)


def _credential(**overrides) -> RewardApprovalCredential:
    fields = dict(approved_by="reviewer-1", proposal_ref="proposal-consistency",
                  approved_at=datetime.utcnow(), reason="3B3-3 一致性契约测试")
    fields.update(overrides)
    return RewardApprovalCredential(**fields)


# ------------------------------------------------------------------------
# 1. 同 RewardVersion 同输入同输出（契约级，覆盖首个模板）
# ------------------------------------------------------------------------

def test_same_version_same_input_is_deterministic_for_default_template():
    """独立的契约级断言（不依赖 test_reward_compute.py 是否被误删/削弱）：
    首个模板同输入两次调用，逐字段完全相等，含 ``components`` 字典。
    """
    spec = build_default_composite_template(tenant_id=TENANT)
    c1 = compute_reward(spec, eval_result_fields=dict(_EVAL_RESULT_FIELDS),
                        outcome_fields=dict(_OUTCOME_FIELDS))
    c2 = compute_reward(spec, eval_result_fields=dict(_EVAL_RESULT_FIELDS),
                        outcome_fields=dict(_OUTCOME_FIELDS))
    assert c1 == c2
    assert c1.scalar_value == c2.scalar_value
    assert c1.components == c2.components


def test_repeated_calls_over_many_iterations_stay_identical():
    """不止跑两遍——多次重复调用，任意一次都不能与首次结果分叉。"""
    spec = build_default_composite_template(tenant_id=TENANT)
    baseline = compute_reward(
        spec, eval_result_fields=dict(_EVAL_RESULT_FIELDS),
        outcome_fields=dict(_OUTCOME_FIELDS))
    for _ in range(20):
        result = compute_reward(
            spec, eval_result_fields=dict(_EVAL_RESULT_FIELDS),
            outcome_fields=dict(_OUTCOME_FIELDS))
        assert result == baseline


def test_dict_key_order_shuffle_does_not_affect_result_for_default_template():
    """结果只依赖入参的值,不依赖调用方构造字典时用的键序——覆盖两个
    信号来源字典的多种键序排列组合,不止正序/逆序两种。
    """
    spec = build_default_composite_template(tenant_id=TENANT)
    baseline = compute_reward(
        spec, eval_result_fields=dict(_EVAL_RESULT_FIELDS),
        outcome_fields=dict(_OUTCOME_FIELDS))

    orderings = [
        dict(reversed(list(_EVAL_RESULT_FIELDS.items()))),
        dict(sorted(_EVAL_RESULT_FIELDS.items(), key=lambda kv: kv[0])),
        dict(sorted(_EVAL_RESULT_FIELDS.items(),
                    key=lambda kv: kv[0], reverse=True)),
    ]
    outcome_orderings = [
        dict(reversed(list(_OUTCOME_FIELDS.items()))),
        dict(sorted(_OUTCOME_FIELDS.items(), key=lambda kv: kv[0])),
    ]
    for eval_fields in orderings:
        for outcome_fields in outcome_orderings:
            shuffled = compute_reward(
                spec, eval_result_fields=eval_fields,
                outcome_fields=outcome_fields)
            assert shuffled == baseline


def test_two_independently_constructed_spec_instances_produce_identical_results():
    """跨进程稳定性的最佳可测近似：两个字段值完全相同但对象身份不同的
    ``RewardSpec`` 实例（模拟"另一个进程独立从库里查出的同一版本行"），
    同一输入字典，必须产出逐字段相等的 ``RewardComputation``——结果只
    应该依赖字段值，不依赖对象身份/构造顺序/进程内存布局。
    """
    spec_a = build_default_composite_template(tenant_id=TENANT)
    spec_b = build_default_composite_template(tenant_id=TENANT)
    assert spec_a is not spec_b  # 确保确实是两个独立对象,不是抄近路复用

    c_a = compute_reward(spec_a, eval_result_fields=dict(_EVAL_RESULT_FIELDS),
                         outcome_fields=dict(_OUTCOME_FIELDS))
    c_b = compute_reward(spec_b, eval_result_fields=dict(_EVAL_RESULT_FIELDS),
                         outcome_fields=dict(_OUTCOME_FIELDS))
    assert c_a == c_b


async def test_same_version_persisted_twice_computes_identically(db_session):
    """把"同版本"落到真实数据库两次取回（同一 spec_key/version，两行
    ``RewardSpec`` 对象各自独立 select 出来），验证确定性不受 ORM 会话
    身份影响——比纯内存两个实例的近似更贴近"跨进程"这条要求的字面意思。
    """
    tpl = build_default_composite_template(tenant_id=TENANT)
    persisted = await repo.apply_reward_update(
        db_session, spec_key="consistency-persisted", tenant_id=TENANT,
        credential=_credential(), kind=tpl.kind,
        objective_expr=tpl.objective_expr, terms=tpl.terms,
        description=tpl.description, created_by=tpl.created_by)

    from sqlalchemy import select
    from thor.domain.reward_models import RewardSpec
    persisted_id = persisted.id
    # 清空会话身份映射，逼 SQLAlchemy 真正重新实例化一行 ORM 对象——
    # 不清空的话 session.execute 会命中身份映射直接返回同一个 Python
    # 对象，测不出"跨对象身份的确定性"这条要求。
    db_session.expunge_all()
    reloaded = (await db_session.execute(
        select(RewardSpec).where(RewardSpec.id == persisted_id)
        )).scalar_one()
    assert reloaded is not persisted  # 不同 Python 对象

    c1 = compute_reward(persisted, eval_result_fields=dict(_EVAL_RESULT_FIELDS),
                        outcome_fields=dict(_OUTCOME_FIELDS))
    c2 = compute_reward(reloaded, eval_result_fields=dict(_EVAL_RESULT_FIELDS),
                        outcome_fields=dict(_OUTCOME_FIELDS))
    assert c1 == c2


# ------------------------------------------------------------------------
# 2. 改版无人审被拦（已有覆盖，钉子断言防止被误删/削弱）
# ------------------------------------------------------------------------

def test_unauthorized_reward_spec_change_has_dedicated_coverage():
    """出口验收 #6「改 RewardSpec 无人审被拦截（测试）」的字面断言已由
    ``test_reward_registry.py::test_apply_without_credential_is_rejected``
    覆盖——3B3-3 不重写这条测试，只确认它仍然存在、仍然断言正确的异常
    类型，防止后续改动悄悄把这条覆盖删掉或削弱成不再断言异常。
    """
    target = _TESTS_DIR / "test_reward_registry.py"
    assert target.is_file(), (
        f"{target} missing — 出口验收 #6（改 RewardSpec 无人审被拦截）"
        "会失去唯一覆盖")
    content = target.read_text(encoding="utf-8")
    assert "test_apply_without_credential_is_rejected" in content
    assert "RewardApprovalError" in content
    assert "credential=None" in content


# ------------------------------------------------------------------------
# 3. expr↔terms 不一致被拒（纯函数级）
# ------------------------------------------------------------------------

def test_default_template_expr_and_terms_are_mutually_consistent():
    """正向对照：既有首个模板必须能过校验（不修则不过——本任务已按
    校验规则修正了 DEFAULT_COMPOSITE_OBJECTIVE_EXPR 的数值字面量格式，
    见 app.domain.reward_models 该常量定义处的说明）。
    """
    validate_expr_terms_consistency(
        DEFAULT_COMPOSITE_OBJECTIVE_EXPR, list(DEFAULT_COMPOSITE_TERMS))
    reconstructed = reconstruct_expr_from_terms(list(DEFAULT_COMPOSITE_TERMS))
    assert reconstructed.replace(" ", "").lower() == \
        DEFAULT_COMPOSITE_OBJECTIVE_EXPR.replace(" ", "").lower()


def test_mismatched_expr_and_terms_are_rejected():
    with pytest.raises(RewardRegistryError, match="drift"):
        validate_expr_terms_consistency(
            "correctness*0.9",
            [{"name": "correctness", "weight": 0.35, "sign": "+"}])


def test_mismatch_error_message_reports_both_normalized_texts():
    """错误信息必须给出两份规范化文本供人工比对——不是一句「不一致」
    就完事，要能一眼看出具体哪里不一致。
    """
    with pytest.raises(RewardRegistryError) as exc_info:
        validate_expr_terms_consistency(
            "correctness*0.9",
            [{"name": "correctness", "weight": 0.35, "sign": "+"}])
    message = str(exc_info.value)
    assert "correctness*0.35" in message  # terms 重构出的规范文本
    assert "correctness*0.9" in message   # 传入的 objective_expr


def test_whitespace_and_case_differences_are_not_treated_as_drift():
    """规范化比对对空白与大小写不敏感——人工敲公式的换行/缩进/大小写
    习惯不该触发误报。
    """
    noisy_expr = (
        "  CORRECTNESS*0.35+business_value*0.25\n"
        "  +USER_satisfaction*0.2+safety*0.2-normalized_cost_penalty"
        "-LATENCY_penalty  ")
    validate_expr_terms_consistency(noisy_expr, list(DEFAULT_COMPOSITE_TERMS))


def test_empty_terms_skips_validation():
    """terms 为空时校验直接放行——没有结构化数据可比对,"一致性"这个
    问题本身不适用（空 terms 本身的报错是 compute_reward 的职责，不是
    这条校验的职责,两处各司其职）。
    """
    validate_expr_terms_consistency("anything goes, nothing to check", [])
    validate_expr_terms_consistency("anything goes, nothing to check", None)


def test_malformed_term_cannot_be_reconstructed_and_is_rejected():
    with pytest.raises(RewardRegistryError):
        validate_expr_terms_consistency(
            "x", [{"weight": 1.0, "sign": "+"}])  # 缺 name
    with pytest.raises(RewardRegistryError):
        validate_expr_terms_consistency(
            "x", [{"name": "x", "sign": "+"}])  # 缺 weight
    with pytest.raises(RewardRegistryError):
        validate_expr_terms_consistency(
            "x", [{"name": "x", "weight": 1.0, "sign": "*"}])  # sign 非法


def test_term_order_matters_for_reconstruction():
    """顺序本身是表达的一部分——同样两项、调换顺序,重构文本不同,与一个
    固定顺序写死的 objective_expr 比对会被判定为不一致。
    """
    terms_forward = [
        {"name": "a", "weight": 0.5, "sign": "+"},
        {"name": "b", "weight": 0.5, "sign": "-"},
    ]
    terms_backward = [
        {"name": "b", "weight": 0.5, "sign": "-"},
        {"name": "a", "weight": 0.5, "sign": "+"},
    ]
    expr = "a*0.5 - b*0.5"
    validate_expr_terms_consistency(expr, terms_forward)
    with pytest.raises(RewardRegistryError):
        validate_expr_terms_consistency(expr, terms_backward)


# ------------------------------------------------------------------------
# 4. 漂移模板（改一边不改另一边）在 apply_reward_update 落库路径被拒
# ------------------------------------------------------------------------

async def test_apply_reward_update_rejects_expr_terms_mismatch(db_session):
    with pytest.raises(RewardRegistryError, match="drift"):
        await repo.apply_reward_update(
            db_session, spec_key="drift-fresh-spec", tenant_id=TENANT,
            credential=_credential(), kind="scalar",
            objective_expr="correctness*0.9",
            terms=[{"name": "correctness", "weight": 0.35, "sign": "+"}])

    from sqlalchemy import func, select
    from thor.domain.reward_models import RewardSpec
    count = (await db_session.execute(
        select(func.count()).select_from(RewardSpec).where(
            RewardSpec.tenant_id == TENANT,
            RewardSpec.spec_key == "drift-fresh-spec"))).scalar_one()
    assert count == 0  # 拒绝后不能"拒绝了但还是落了一半"


async def test_apply_reward_update_rejects_expr_edited_without_terms(db_session):
    """典型漂移场景之一：有人手改了 objective_expr 里的一个权重数字,
    但忘了同步改 terms 里对应的 weight（terms 原封不动）。
    """
    drifted_expr = DEFAULT_COMPOSITE_OBJECTIVE_EXPR.replace(
        "correctness*0.35", "correctness*0.99")
    with pytest.raises(RewardRegistryError, match="drift"):
        await repo.apply_reward_update(
            db_session, spec_key="drift-expr-edited", tenant_id=TENANT,
            credential=_credential(), kind="scalar",
            objective_expr=drifted_expr, terms=list(DEFAULT_COMPOSITE_TERMS))


async def test_apply_reward_update_rejects_terms_edited_without_expr(db_session):
    """反过来的漂移场景：有人改了 terms 里某一项权重（真正会影响计算的
    那份数据），却没有把 objective_expr 的字面文本同步改掉——审批人读到
    的公式文本会撒谎。
    """
    drifted_terms = [dict(t) for t in DEFAULT_COMPOSITE_TERMS]
    drifted_terms[0] = dict(drifted_terms[0], weight=0.99)  # correctness 0.35→0.99
    with pytest.raises(RewardRegistryError, match="drift"):
        await repo.apply_reward_update(
            db_session, spec_key="drift-terms-edited", tenant_id=TENANT,
            credential=_credential(), kind="scalar",
            objective_expr=DEFAULT_COMPOSITE_OBJECTIVE_EXPR,
            terms=drifted_terms)


async def test_apply_reward_update_accepts_consistent_default_template(db_session):
    """正向对照：未经修改的首个模板必须能顺利落库——校验不能把合法数据
    也一并拦下。
    """
    tpl = build_default_composite_template(tenant_id=TENANT)
    persisted = await repo.apply_reward_update(
        db_session, spec_key="consistency-accept", tenant_id=TENANT,
        credential=_credential(), kind=tpl.kind,
        objective_expr=tpl.objective_expr, terms=tpl.terms,
        description=tpl.description, created_by=tpl.created_by)
    assert persisted.version == 1
    assert persisted.objective_expr == DEFAULT_COMPOSITE_OBJECTIVE_EXPR


async def test_apply_reward_update_accepts_consistently_extended_terms(db_session):
    """加一项且两边同步改（既改 terms 也改 objective_expr 的字面文本）
    是合法的升版路径，不应被误伤——校验的目标是拦"漂移"，不是拦"改动
    本身"。
    """
    extended_terms = [*DEFAULT_COMPOSITE_TERMS,
                      {"name": "churn_risk", "weight": 1.0, "sign": "-"}]
    extended_expr = DEFAULT_COMPOSITE_OBJECTIVE_EXPR + " - churn_risk"
    persisted = await repo.apply_reward_update(
        db_session, spec_key="consistency-extended", tenant_id=TENANT,
        credential=_credential(), kind="scalar",
        objective_expr=extended_expr, terms=extended_terms,
        description="v1：加一项流失风险惩罚，两边同步")
    assert persisted.terms[-1]["name"] == "churn_risk"
