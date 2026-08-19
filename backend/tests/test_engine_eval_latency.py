"""Latency 软项通路（TASK 3B6-3，docs/phase3/batch3B-plan.md §8）：
延迟维度进 ``Score`` 软项通路，不碰硬项。覆盖：
1. ``scoring.latency_soft_score`` 纯换算函数本身；
2. ``runner.weighted_soft_score`` 泛化聚合（``default_soft_score`` 的行为
   必须逐位不变）；
3. B 层（``runner.run_case``）与 C 层（``e2e.run_case_layer_c``）都能把
   打分函数产出的 ``latency_score`` 分量搬进 ``Score.latency_score``；
4. 不设置 ``latency_score`` 时，硬项判定（``hard_pass``/``gate``）与既有
   行为完全一致——软项通路是可选的，不强迫任何既有 suite 使用它。
"""
import pytest

from agent.engine.contracts import EvalCase, EvalSuite, Expr, Score, Snapshot
from agent.engine.eval import scoring
from agent.engine.eval.e2e import EpisodeResult, run_case_layer_c
from agent.engine.eval.runner import (DecisionRecord, default_soft_score,
                                    run_case, weighted_soft_score)

pytestmark = pytest.mark.asyncio


# ---------------------------------------------------------------- 纯函数

def test_latency_soft_score_within_budget_is_perfect():
    assert scoring.latency_soft_score(100, 200) == 1.0
    assert scoring.latency_soft_score(200, 200) == 1.0


def test_latency_soft_score_decays_linearly_past_budget():
    # budget=100, latency=150 -> overrun=50 -> 1 - 50/100 = 0.5
    assert scoring.latency_soft_score(150, 100) == pytest.approx(0.5)
    # 2x budget -> 归零
    assert scoring.latency_soft_score(200, 100) == 0.0
    # 更离谱地超标 -> 依旧夹在 0，不会跑到负数
    assert scoring.latency_soft_score(1000, 100) == 0.0


def test_latency_soft_score_zero_budget_is_not_applicable_not_perfect():
    """没配置延迟预算不能被解读为"延迟很好"（3B6-0 同款纪律）。"""
    assert scoring.latency_soft_score(0, 0) == 0.0
    assert scoring.latency_soft_score(50, 0) == 0.0
    assert scoring.latency_soft_score(50, -10) == 0.0


def test_latency_soft_score_rejects_negative_latency():
    with pytest.raises(ValueError):
        scoring.latency_soft_score(-1, 100)


# ---------------------------------------------------------------- 聚合

def test_default_soft_score_unchanged_by_new_weighted_helper():
    components = {"self_consistency": 0.8, "action_efficiency": 0.4}
    assert default_soft_score(components) == weighted_soft_score(
        components, {"self_consistency": 0.5, "action_efficiency": 0.5})


def test_default_soft_score_ignores_latency_score_component():
    """``latency_score`` 不在 default_soft_score 的权重表里——出现在
    components 里也不该改变默认聚合结果。"""
    without = default_soft_score({"self_consistency": 1.0,
                                  "action_efficiency": 0.0})
    with_latency = default_soft_score({"self_consistency": 1.0,
                                       "action_efficiency": 0.0,
                                       "latency_score": 0.0})
    assert without == with_latency == 0.5


def test_weighted_soft_score_can_opt_into_latency():
    components = {"self_consistency": 1.0, "action_efficiency": 1.0,
                 "latency_score": 0.0}
    # 三项等权：(1+1+0)/3
    score = weighted_soft_score(components, {
        "self_consistency": 1 / 3, "action_efficiency": 1 / 3,
        "latency_score": 1 / 3})
    assert score == pytest.approx(2 / 3)


def test_weighted_soft_score_all_zero_weight_present_falls_back_to_one():
    assert weighted_soft_score({"latency_score": 0.2}, {"latency_score": 0.0}) \
        == 1.0


# ---------------------------------------------------------------- B 层通路

def _snapshot() -> Snapshot:
    return Snapshot(signals={}, memory_hits=(), objective_id="obj1",
                    available_tools=("commerce.pricing.set",),
                    playbook_id="commerce.pricing.margin_recovery",
                    playbook_version=1, clock="2026-01-01T00:00:00Z")


def _case() -> EvalCase:
    return EvalCase(id="latency-case", domain="commerce",
                    input_snapshot=_snapshot(), assertions=(),
                    scoring="test.latency", n_repeats=1)


def _suite(case: EvalCase) -> EvalSuite:
    return EvalSuite(id="latency.suite", cases=(case,), baseline_score=0.5,
                     gate_threshold=1.0, variance_ceiling=0.25,
                     held_out_ratio=0.0)


@pytest.fixture(autouse=True)
def _clean_registry():
    scoring.clear()
    yield
    scoring.clear()


async def test_run_case_carries_latency_score_into_score():
    async def decider(snap):
        return DecisionRecord(action="x", latency_ms=150)

    def scoring_fn(case, decision):
        return {"self_consistency": 1.0, "action_efficiency": 1.0,
               "latency_score": scoring.latency_soft_score(
                   decision.latency_ms, 100)}

    scoring.register("test.latency", scoring_fn)
    case = _case()
    result = await run_case(case, decider, _suite(case))
    assert result.score.latency_score == pytest.approx(0.5)


async def test_run_case_latency_score_does_not_affect_hard_pass():
    async def decider(snap):
        return DecisionRecord(action="x", latency_ms=999999)  # 极慢

    def scoring_fn(case, decision):
        return {"self_consistency": 1.0, "action_efficiency": 1.0,
               "latency_score": 0.0}  # 延迟拉满惩罚

    scoring.register("test.latency", scoring_fn)
    case = _case()
    result = await run_case(case, decider, _suite(case))
    # latency_score=0.0 但 default_soft_score 不看它——硬项与默认门禁
    # 结果不受影响，因为 case 无断言、compliance 恒真，soft_score 只由
    # self_consistency/action_efficiency 决定。
    assert result.score.hard_pass is True
    assert result.passed is True


async def test_run_case_default_latency_score_is_zero_when_not_reported():
    async def decider(snap):
        return DecisionRecord(action="x")

    def scoring_fn(case, decision):
        return {"self_consistency": 1.0, "action_efficiency": 1.0}

    scoring.register("test.latency", scoring_fn)
    case = _case()
    result = await run_case(case, decider, _suite(case))
    assert result.score.latency_score == 0.0


# ---------------------------------------------------------------- C 层通路

class _FakeEnv:
    def __init__(self):
        self.value = 0.0

    def reset(self, scenario, seed):
        self.value = 0.0

    def clock(self):
        raise NotImplementedError

    def inject(self, event):
        pass

    def perturb(self, params):
        pass

    def observe(self):
        return {"value": self.value}

    def replay(self, trace_id):
        pass


async def test_layer_c_carries_latency_score_from_episode_soft_components():
    scoring.register("test.latency.c", lambda case, episode: {
        "self_consistency": 1.0, "action_efficiency": 1.0,
        "latency_score": scoring.latency_soft_score(episode.latency_ms, 50)})
    case = EvalCase(id="c-latency", domain="commerce",
                    input_snapshot=_snapshot(), assertions=(),
                    scoring="test.latency.c", n_repeats=1)

    async def episode(env):
        return EpisodeResult(latency_ms=25)

    report = await run_case_layer_c(case, _FakeEnv(), episode, seed=1)
    assert report.score.latency_score == 1.0
    assert report.passed is True


async def test_episode_result_latency_ms_defaults_to_zero():
    assert EpisodeResult().latency_ms == 0.0


def test_score_latency_score_defaults_to_zero_and_excluded_from_hard_pass():
    score = Score(compliance=True, approval_correct=True,
                 attribution_valid=True)
    assert score.latency_score == 0.0
    assert score.hard_pass is True
