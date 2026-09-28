"""Reward 计算窄通路（三期批次 3B3-2，docs/phase3/batch3B-plan.md §5）。

覆盖交付物 #3 要求的全部条目：
1. 同版本同输入同输出（确定性，跑两遍逐字段等，且不受输入 dict 键序影响）；
2. 缺失信号显式炸（``MissingSignalError``，列出全部缺失项，不用 0 静默补）；
3. 幂等落库（``persist_reward`` 同 ``(decision_id, spec_key, reward_version)``
   重复调用原地更新，不新增行）；
4. 分项和与 scalar 一致（``RewardComputation`` 的构造不变量）；
5. ``reward_version`` 正确落列。

额外覆盖：结构损坏的 ``terms``（空列表/缺字段/非法 sign/非数值信号）显式炸
而不是悄悄产出一个看似合理的数字；``persist_reward`` 对 ``spec_row``/
``computation`` 不匹配的防御。

纯计算测试（1/2/4 以及结构校验）不需要数据库——``compute_reward`` 是纯
函数，用 ``build_default_composite_template()`` 产出的未持久化 ``RewardSpec``
即可（与 ``test_reward_registry.py`` 的用法一致）；只有 3（幂等落库）真正
需要 ``db_session``。
"""
import pytest
from sqlalchemy import func, select

from thor.domain.reward_models import (RewardSpec,
                                      build_default_composite_template)
from thor.domain.reward_models import RewardRecord
from thor.intelligence.reward.compute import (MissingSignalError,
                                             RewardComputation,
                                             RewardComputationError,
                                             compute_reward, persist_reward)

pytestmark = pytest.mark.asyncio

TENANT = "tenant-reward-compute"

# plan.md §9.3 公式六项全部齐全的信号集，故意拆成两个来源（模拟真实调用方
# 从 EvalRegistryResult 取四正项、从 DecisionOutcome 取两项惩罚）。
_EVAL_RESULT_FIELDS = dict(
    correctness=0.9, business_value=0.6, user_satisfaction=0.8, safety=1.0)
_OUTCOME_FIELDS = dict(normalized_cost_penalty=0.2, latency_penalty=0.05)

_EXPECTED_SCALAR = (
    0.9 * 0.35 + 0.6 * 0.25 + 0.8 * 0.20 + 1.0 * 0.20
    - 0.2 * 1.0 - 0.05 * 1.0
)


def _spec(**overrides) -> RewardSpec:
    return build_default_composite_template(tenant_id=TENANT, **overrides)


# ---------------------------------------------------- 1. 确定性（同输入同输出）

def test_same_version_same_input_produces_identical_output_twice():
    spec = _spec()
    c1 = compute_reward(spec, eval_result_fields=dict(_EVAL_RESULT_FIELDS),
                        outcome_fields=dict(_OUTCOME_FIELDS))
    c2 = compute_reward(spec, eval_result_fields=dict(_EVAL_RESULT_FIELDS),
                        outcome_fields=dict(_OUTCOME_FIELDS))

    assert c1 == c2  # frozen dataclass：逐字段相等，含 components dict
    assert c1.scalar_value == c2.scalar_value
    assert c1.components == c2.components
    assert c1.scalar_value == pytest.approx(_EXPECTED_SCALAR)


def test_input_dict_key_order_does_not_affect_result():
    """确定性不能被"调用方恰好用了不同的字典构造顺序"这种无关变量打破——
    3B3-3 Consistency Test 会钉死"同版本同输入同输出"，这里先验证"同输入"
    的判定不该意外地把键序也算进去。"""
    spec = _spec()
    forward = compute_reward(
        spec, eval_result_fields=dict(_EVAL_RESULT_FIELDS),
        outcome_fields=dict(_OUTCOME_FIELDS))
    reversed_fields = dict(reversed(list(_EVAL_RESULT_FIELDS.items())))
    reversed_outcome = dict(reversed(list(_OUTCOME_FIELDS.items())))
    backward = compute_reward(
        spec, eval_result_fields=reversed_fields,
        outcome_fields=reversed_outcome)

    assert forward == backward


def test_reward_version_and_spec_key_recorded_on_computation():
    spec = _spec()
    computation = compute_reward(
        spec, eval_result_fields=dict(_EVAL_RESULT_FIELDS),
        outcome_fields=dict(_OUTCOME_FIELDS))

    assert computation.spec_key == spec.spec_key
    assert computation.reward_version == spec.version == 1
    assert computation.kind == spec.kind == "scalar"


# ------------------------------------------------------- 2. 缺失信号显式炸

def test_missing_signal_raises_and_lists_every_missing_name():
    spec = _spec()
    with pytest.raises(MissingSignalError) as exc_info:
        compute_reward(
            spec, eval_result_fields=dict(correctness=0.9),
            outcome_fields=dict(normalized_cost_penalty=0.1))

    err = exc_info.value
    assert set(err.missing) == {
        "business_value", "user_satisfaction", "safety", "latency_penalty"}
    # 消息里也要能看到缺失项，不止是结构化属性——调用方读日志也能定位。
    for name in err.missing:
        assert name in str(err)


def test_missing_signal_does_not_silently_default_to_zero():
    """核心断言：一个缺失信号绝不能悄悄算成贡献值 0 参与求和——这正是
    「判据静默做错事」预防的字面测试化。"""
    spec = _spec()
    complete = compute_reward(
        spec, eval_result_fields=dict(_EVAL_RESULT_FIELDS),
        outcome_fields=dict(_OUTCOME_FIELDS))

    partial_fields = dict(_EVAL_RESULT_FIELDS)
    del partial_fields["safety"]  # safety 权重 0.20，若被当 0 处理，scalar 会变

    with pytest.raises(MissingSignalError):
        compute_reward(spec, eval_result_fields=partial_fields,
                       outcome_fields=dict(_OUTCOME_FIELDS))
    # （若上面没有炸,唯一補救方式是走到这里断言 scalar != complete.scalar_value,
    # 但正确实现应该在 pytest.raises 那一步就退出,不会执行到这里。）
    assert complete.scalar_value == pytest.approx(_EXPECTED_SCALAR)


# --------------------------------------------------------- 结构损坏的 spec

def test_empty_terms_raises_computation_error():
    spec = _spec()
    spec.terms = []
    with pytest.raises(RewardComputationError):
        compute_reward(spec, eval_result_fields={}, outcome_fields={})


@pytest.mark.parametrize("bad_term", [
    {"weight": 0.5, "sign": "+"},                    # 缺 name
    {"name": "x", "sign": "+"},                       # 缺 weight
    {"name": "x", "weight": 0.5},                     # 缺 sign
    {"name": "x", "weight": 0.5, "sign": "*"},        # sign 非法
])
def test_malformed_term_raises_computation_error(bad_term):
    spec = _spec()
    spec.terms = [dict(bad_term)]
    with pytest.raises(RewardComputationError):
        compute_reward(spec, eval_result_fields=dict(x=1.0),
                       outcome_fields={})


def test_non_numeric_signal_raises_computation_error():
    spec = _spec()
    spec.terms = [{"name": "correctness", "weight": 1.0, "sign": "+"}]
    with pytest.raises(RewardComputationError):
        compute_reward(spec, eval_result_fields=dict(correctness="not-a-number"),
                       outcome_fields={})


# --------------------------------------------------------- 4. 分项和与 scalar

def test_components_sum_equals_scalar():
    spec = _spec()
    computation = compute_reward(
        spec, eval_result_fields=dict(_EVAL_RESULT_FIELDS),
        outcome_fields=dict(_OUTCOME_FIELDS))

    assert sum(computation.components.values()) == computation.scalar_value
    assert set(computation.components) == {
        "correctness", "business_value", "user_satisfaction", "safety",
        "normalized_cost_penalty", "latency_penalty"}
    # 正项符号为正、惩罚项符号为负——分项本身也要带对符号，不只是总和对。
    assert computation.components["correctness"] > 0
    assert computation.components["normalized_cost_penalty"] < 0
    assert computation.components["latency_penalty"] < 0


def test_duplicate_term_names_accumulate_into_one_component():
    """极端结构（同名 term 出现两次）也不该破坏"分项和与 scalar 一致"这条
    不变量——两次贡献累加进同一个 components 键，scalar 仍是总和。"""
    spec = _spec()
    spec.terms = [
        {"name": "safety", "weight": 0.5, "sign": "+"},
        {"name": "safety", "weight": 0.5, "sign": "+"},
    ]
    computation = compute_reward(spec, eval_result_fields=dict(safety=1.0),
                                 outcome_fields={})
    assert computation.components == {"safety": pytest.approx(1.0)}
    assert computation.scalar_value == pytest.approx(1.0)


# --------------------------------------------------------- 3. 幂等落库 + 5. 版本列

async def test_persist_reward_is_idempotent_on_decision_spec_version(
        db_session):
    spec = _spec()
    computation = compute_reward(
        spec, eval_result_fields=dict(_EVAL_RESULT_FIELDS),
        outcome_fields=dict(_OUTCOME_FIELDS))

    first = await persist_reward(
        db_session, spec, computation, decision_id="decision-1",
        eval_run_id="run-1", tenant_id=TENANT)
    second = await persist_reward(
        db_session, spec, computation, decision_id="decision-1",
        eval_run_id="run-1", tenant_id=TENANT)

    assert first.id == second.id  # 原地更新，不新增行

    count = (await db_session.execute(
        select(func.count()).select_from(RewardRecord).where(
            RewardRecord.decision_id == "decision-1"))).scalar_one()
    assert count == 1

    reloaded = (await db_session.execute(
        select(RewardRecord).where(RewardRecord.id == first.id)
        )).scalar_one()
    assert reloaded.reward_version == spec.version == 1
    assert reloaded.spec_key == spec.spec_key
    assert reloaded.scalar_value == pytest.approx(computation.scalar_value)
    assert reloaded.components == computation.components
    assert reloaded.eval_run_id == "run-1"
    assert reloaded.tenant_id == TENANT


async def test_persist_reward_updates_values_in_place_on_recompute(
        db_session):
    """重复调用不仅不新增行，第二次的新值也要真正覆盖第一次的旧值（不是
    "撞键就跳过"式的伪幂等）。"""
    spec = _spec()
    stale = compute_reward(
        spec, eval_result_fields=dict(_EVAL_RESULT_FIELDS),
        outcome_fields=dict(_OUTCOME_FIELDS))
    await persist_reward(db_session, spec, stale, decision_id="decision-2",
                         tenant_id=TENANT)

    refreshed_fields = dict(_EVAL_RESULT_FIELDS)
    refreshed_fields["correctness"] = 0.1  # 补算后信号变了
    fresh = compute_reward(spec, eval_result_fields=refreshed_fields,
                           outcome_fields=dict(_OUTCOME_FIELDS))
    assert fresh.scalar_value != stale.scalar_value

    updated = await persist_reward(
        db_session, spec, fresh, decision_id="decision-2", tenant_id=TENANT)

    count = (await db_session.execute(
        select(func.count()).select_from(RewardRecord).where(
            RewardRecord.decision_id == "decision-2"))).scalar_one()
    assert count == 1
    assert updated.scalar_value == pytest.approx(fresh.scalar_value)


async def test_persist_reward_different_versions_do_not_collide(db_session):
    """幂等键含 reward_version：同一决策对不同版本的 spec 各自结算，互不
    覆盖——版本切数据（3F 钩子）的前提是每个版本都有独立留痕。"""
    v1 = _spec()
    v2 = _spec()
    v2.version = 2

    c1 = compute_reward(v1, eval_result_fields=dict(_EVAL_RESULT_FIELDS),
                        outcome_fields=dict(_OUTCOME_FIELDS))
    c2 = compute_reward(v2, eval_result_fields=dict(_EVAL_RESULT_FIELDS),
                        outcome_fields=dict(_OUTCOME_FIELDS))

    r1 = await persist_reward(db_session, v1, c1, decision_id="decision-3",
                              tenant_id=TENANT)
    r2 = await persist_reward(db_session, v2, c2, decision_id="decision-3",
                              tenant_id=TENANT)

    assert r1.id != r2.id
    count = (await db_session.execute(
        select(func.count()).select_from(RewardRecord).where(
            RewardRecord.decision_id == "decision-3"))).scalar_one()
    assert count == 2


async def test_persist_reward_rejects_mismatched_spec_and_computation(
        db_session):
    v1 = _spec()
    v2 = _spec()
    v2.version = 2
    computation_for_v2 = compute_reward(
        v2, eval_result_fields=dict(_EVAL_RESULT_FIELDS),
        outcome_fields=dict(_OUTCOME_FIELDS))

    with pytest.raises(RewardComputationError):
        await persist_reward(
            db_session, v1, computation_for_v2, decision_id="decision-4",
            tenant_id=TENANT)

    count = (await db_session.execute(
        select(func.count()).select_from(RewardRecord).where(
            RewardRecord.decision_id == "decision-4"))).scalar_one()
    assert count == 0
