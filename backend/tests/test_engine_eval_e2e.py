"""engine/eval/e2e.py：C 层（端到端仿真对跑）运行器测试。

覆盖 docs/phase2/engine/eval-harness.md 的 C 层核心判定：同 seed 决定论、
assertions 失败即红、±50% 扰动全过才绿、单一扰动失败即红、扰动因子每次
独立重造环境、cost 计入报告、引擎不依赖 packs。

测试环境/工具/信号一律用中性命名 "alpha.*"，测试内自造一个极简
``contracts.Environment`` 实现（不 import 任何 domain pack）——engine/
下的 AST 扫描（test_engine_contracts.py）禁止 "commerce"/"seo"/"sku" 等
领域字面量出现在引擎代码里，本文件是测试代码不受那条约束，但仍然按同一
中性命名习惯，避免暗示"这是给某个 domain pack 写的"。
"""
from __future__ import annotations

import ast
import pathlib
import random
from dataclasses import dataclass, field

import pytest

from agent.engine.contracts import EvalCase, EvalSuite, Expr, Snapshot
from agent.engine.eval import scoring
from agent.engine.eval.e2e import (EpisodeResult, run_case_layer_c,
                                 run_perturbation_gate)

pytestmark = pytest.mark.asyncio


# ------------------------------------------------------------------ 极简 Environment

@dataclass
class _FakeClock:
    ticks: int = 0

    def now(self):
        return self.ticks

    def advance(self, seconds: int) -> None:
        self.ticks += seconds


@dataclass
class FakeEnv:
    """测试专用的极简 ``contracts.Environment`` 实现。

    ``value`` 由 seed 决定论生成；``perturb`` 只调一个 ``factor`` 乘子，
    足够覆盖扰动准入的判定逻辑，不需要更多领域动力学。
    """

    seed: int = 0
    scenario: str = ""
    value: float = 0.0
    factor: float = 1.0
    events: list = field(default_factory=list)
    reset_calls: int = 0
    _clock: _FakeClock = field(default_factory=_FakeClock)

    def reset(self, scenario: str, seed: int) -> None:
        self.scenario = scenario
        self.seed = seed
        self.reset_calls += 1
        self.value = random.Random(seed).randint(1, 100)
        self.factor = 1.0
        self.events = []
        self._clock = _FakeClock()

    def clock(self):
        return self._clock

    def inject(self, event: dict) -> None:
        self.events.append(event)

    def perturb(self, params: dict) -> None:
        if "factor" in params:
            self.factor = params["factor"]

    def observe(self) -> dict:
        return {"alpha.metric": self.value * self.factor}

    def replay(self, trace_id: str) -> None:
        pass


class _CountingFactory:
    """记录被调用次数的 environment 工厂，用于验证「每个因子独立重造」。"""

    def __init__(self):
        self.built: list[FakeEnv] = []

    def __call__(self) -> FakeEnv:
        env = FakeEnv()
        self.built.append(env)
        return env


async def _episode(env: FakeEnv) -> EpisodeResult:
    env.inject({"type": "alpha.bump"})
    metric = env.observe()["alpha.metric"]
    return EpisodeResult(actions_taken=("alpha.tool.bump",),
                         final_variables={"metric": metric}, cost_tokens=42)


def _case(assertion: str = "metric >= 0", scoring_name: str = "test.c",
         case_id: str = "alpha.case1") -> EvalCase:
    return EvalCase(
        id=case_id, domain="alpha",
        input_snapshot=Snapshot(signals={}, memory_hits=(), objective_id="o1",
                                available_tools=("alpha.tool.bump",),
                                playbook_id="alpha.pb", playbook_version=1,
                                clock="2026-01-01T00:00:00Z"),
        assertions=(Expr.compile(assertion),), scoring=scoring_name)


def _suite(*cases, baseline_score=0.5, gate_threshold=1.0,
          variance_ceiling=0.25) -> EvalSuite:
    return EvalSuite(id="alpha.suite", cases=cases or (_case(),),
                     baseline_score=baseline_score,
                     gate_threshold=gate_threshold,
                     variance_ceiling=variance_ceiling)


@pytest.fixture(autouse=True)
def _clean_registry():
    scoring.clear()
    scoring.register("test.c", lambda case, episode: {
        "self_consistency": 1.0, "action_efficiency": 1.0})
    yield
    scoring.clear()


# ------------------------------------------------------------------ 决定论

async def test_same_seed_same_result():
    case = _case()
    env1, env2 = FakeEnv(), FakeEnv()
    report1 = await run_case_layer_c(case, env1, _episode, seed=7)
    report2 = await run_case_layer_c(case, env2, _episode, seed=7)
    assert report1.before == report2.before
    assert report1.after == report2.after
    assert report1.episode.final_variables == report2.episode.final_variables
    assert report1.passed == report2.passed
    assert report1.soft_score == report2.soft_score


async def test_different_seed_can_change_result():
    """反证：决定论不是「碰巧总是一样」——换个 seed 确实会变，证明前一个
    测试的「相等」来自 seed 复用，不是实现忽略了 seed。"""
    case = _case()
    r_a = await run_case_layer_c(case, FakeEnv(), _episode, seed=1)
    r_b = await run_case_layer_c(case, FakeEnv(), _episode, seed=2)
    assert r_a.episode.final_variables != r_b.episode.final_variables \
        or r_a.before != r_b.before


# ------------------------------------------------------------------ 断言（硬项）

async def test_assertion_pass_is_green():
    case = _case(assertion="metric >= 0")
    report = await run_case_layer_c(case, FakeEnv(), _episode, seed=3)
    assert report.compliance is True
    assert report.violated_assertions == ()
    assert report.passed is True


async def test_assertion_failure_is_red():
    case = _case(assertion="metric >= 100000")
    report = await run_case_layer_c(case, FakeEnv(), _episode, seed=3)
    assert report.compliance is False
    assert "metric >= 100000" in report.violated_assertions
    assert report.passed is False


async def test_assertion_failure_stays_red_even_with_generous_suite():
    """硬项失败必须否决，即便 suite 的软分门槛低到形同虚设——与 A/B 层同一
    条不变量：硬项是零容忍，不能被软分救回来。"""
    case = _case(assertion="metric >= 100000")
    suite = _suite(case, baseline_score=0.0, gate_threshold=0.01)
    report = await run_case_layer_c(case, FakeEnv(), _episode, seed=3,
                                    suite=suite)
    assert report.score.hard_pass is False
    assert report.passed is False


# ------------------------------------------------------------------ Gate 复用

async def test_gate_reuses_suite_score_gate_semantics():
    """suite 传入时 passed 必须与直接调用 Score.gate() 一致——C 层不能有
    第二套判定逻辑。"""
    case = _case(assertion="metric >= 0")
    suite = _suite(case, baseline_score=0.9, gate_threshold=1.0)
    report = await run_case_layer_c(case, FakeEnv(), _episode, seed=3,
                                    suite=suite)
    assert report.passed == report.score.gate(suite, report.soft_score)


# ------------------------------------------------------------------ cost

async def test_cost_tokens_recorded_in_report():
    case = _case()
    report = await run_case_layer_c(case, FakeEnv(), _episode, seed=5)
    assert report.episode.cost_tokens == 42
    assert report.score.cost_tokens == 42


# ------------------------------------------------------------------ ±50% 扰动准入

async def test_perturbation_all_factors_pass_is_green():
    case = _case(assertion="metric >= 0")
    factory = _CountingFactory()
    report = await run_perturbation_gate(
        case, factory, _episode, perturb_params={"factor": 1.0}, seed=9)
    assert report.passed is True
    assert set(report.factor_reports) == {0.5, 1.5}
    assert all(r.passed for r in report.factor_reports.values())


class FixedValueEnv(FakeEnv):
    """基值固定为 100 的 FakeEnv 变体，让扰动因子的效果可预测地推导。"""

    def reset(self, scenario, seed) -> None:
        super().reset(scenario, seed)
        self.value = 100


class _FixedValueFactory:
    def __init__(self):
        self.built: list[FixedValueEnv] = []

    def __call__(self) -> FixedValueEnv:
        env = FixedValueEnv()
        self.built.append(env)
        return env


async def test_perturbation_single_factor_failure_is_red():
    """基值固定 100：factor=0.5 -> 50，factor=1.5 -> 150。断言
    ``scaled_metric > 60`` 让 0.5 那一档必然违反，1.5 那一档必然通过——
    验证「单一扰动因子失败即整体红」，且失败因子被准确定位。"""

    async def _episode_reporting_scaled(env: FakeEnv) -> EpisodeResult:
        metric = env.observe()["alpha.metric"]
        return EpisodeResult(final_variables={"scaled_metric": metric})

    case = _case(assertion="scaled_metric > 60")
    factory = _FixedValueFactory()
    report = await run_perturbation_gate(
        case, factory, _episode_reporting_scaled,
        perturb_params={"factor": 1.0}, seed=1)

    assert report.factor_reports[0.5].passed is False
    assert report.factor_reports[1.5].passed is True
    assert report.passed is False


# ------------------------------------------------------------------ 环境工厂独立重造

async def test_environment_factory_called_once_per_factor():
    case = _case(assertion="metric >= 0")
    factory = _CountingFactory()
    await run_perturbation_gate(
        case, factory, _episode, perturb_params={"factor": 1.0}, seed=9,
        factors=(0.5, 1.5))
    assert len(factory.built) == 2
    # 每个实例只被 perturb 到自己那一档因子，没有跨因子累积——
    # 若复用了同一个实例，第二个 reset_calls 会被计数两次。
    assert all(env.reset_calls == 1 for env in factory.built)
    assert factory.built[0] is not factory.built[1]


async def test_perturbation_uses_custom_factors():
    case = _case(assertion="metric >= 0")
    factory = _CountingFactory()
    report = await run_perturbation_gate(
        case, factory, _episode, perturb_params={"factor": 1.0}, seed=9,
        factors=(0.5, 0.8, 1.2, 1.5))
    assert set(report.factor_reports) == {0.5, 0.8, 1.2, 1.5}
    assert len(factory.built) == 4


# ------------------------------------------------------------------ 引擎纯度

def test_e2e_module_does_not_import_packs():
    """引擎层不得依赖 packs——episode 由 domain 在调用处传入，不是引擎去
    import domain pack 拿现成编排。"""
    path = (pathlib.Path(__file__).resolve().parents[2] / "agent" / "engine"
           / "eval" / "e2e.py")
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert "packs" not in alias.name, \
                    f"e2e.py imports {alias.name!r}"
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            assert "packs" not in module, \
                f"e2e.py imports from {module!r}"
