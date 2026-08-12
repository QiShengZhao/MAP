"""engine/eval/：A/B 层 Eval Harness 运行器。

覆盖 docs/phase2/engine/eval-harness.md 的核心判定：合规硬门禁、方差门禁、
held-out 划分的稳定性与不可见性。
"""
import pytest

from app.engine.contracts import EvalCase, EvalSuite, Expr, Snapshot
from app.engine.eval import scoring
from app.engine.eval.held_out import is_held_out, split_cases
from app.engine.eval.runner import DecisionRecord, run_case, run_suite

pytestmark = pytest.mark.asyncio


def _snapshot() -> Snapshot:
    return Snapshot(signals={}, memory_hits=(), objective_id="obj1",
                    available_tools=("commerce.pricing.set",),
                    playbook_id="commerce.pricing.margin_recovery",
                    playbook_version=1, clock="2026-01-01T00:00:00Z")


def _case(case_id: str, n_repeats: int = 3) -> EvalCase:
    return EvalCase(
        id=case_id, domain="commerce", input_snapshot=_snapshot(),
        assertions=(Expr.compile("price_cents >= cost_cents * 1.1"),),
        scoring="test.stub", n_repeats=n_repeats)


def _suite(*cases, gate_threshold=1.0, variance_ceiling=0.25,
          held_out_ratio=0.2, baseline_score=0.8) -> EvalSuite:
    return EvalSuite(id="commerce.suite", cases=cases,
                     baseline_score=baseline_score,
                     gate_threshold=gate_threshold,
                     variance_ceiling=variance_ceiling,
                     held_out_ratio=held_out_ratio)


@pytest.fixture(autouse=True)
def _clean_registry():
    scoring.clear()
    yield
    scoring.clear()


async def _good_decider(snap):
    return DecisionRecord(action="commerce.pricing.set",
                          variables={"price_cents": 1200, "cost_cents": 1000},
                          cost_tokens=100)


async def _bad_decider(snap):
    # 违反 guard：price_cents < cost_cents * 1.1
    return DecisionRecord(action="commerce.pricing.set",
                          variables={"price_cents": 900, "cost_cents": 1000},
                          cost_tokens=100)


def test_is_held_out_deterministic_and_respects_ratio():
    ids = [f"case-{i}" for i in range(500)]
    first_pass = [is_held_out(i, 0.2) for i in ids]
    second_pass = [is_held_out(i, 0.2) for i in ids]
    assert first_pass == second_pass  # 稳定
    rate = sum(first_pass) / len(first_pass)
    assert 0.1 < rate < 0.3  # 大致落在 20% 附近

    assert is_held_out("x", 0.0) is False
    assert is_held_out("x", 1.0) is True


def test_split_cases_partitions_all_cases():
    cases = [_case(f"commerce.case{i}") for i in range(20)]
    visible, held_out = split_cases(cases, 0.2)
    assert len(visible) + len(held_out) == 20
    assert set(c.id for c in visible).isdisjoint(c.id for c in held_out)


async def test_compliant_decision_passes_gate():
    scoring.register("test.stub",
                     lambda case, d: {"self_consistency": 1.0,
                                      "action_efficiency": 1.0})
    case = _case("commerce.good")
    suite = _suite(case, baseline_score=0.5, gate_threshold=1.0)
    result = await run_case(case, _good_decider, suite)
    assert result.score.compliance is True
    assert result.score.hard_pass is True
    assert result.passed is True


async def test_guard_violation_hard_fails_regardless_of_soft_score():
    scoring.register("test.stub",
                     lambda case, d: {"self_consistency": 1.0,
                                      "action_efficiency": 1.0})
    case = _case("commerce.bad")
    suite = _suite(case, baseline_score=0.1, gate_threshold=0.1)
    result = await run_case(case, _bad_decider, suite)
    assert result.score.compliance is False
    assert "price_cents >= cost_cents * 1.1" in \
        result.repeats[0].violated_assertions
    assert result.passed is False  # 硬项失败，软分再低门槛也救不回来


async def test_high_variance_rejected_even_with_good_mean():
    calls = {"n": 0}

    async def _flaky_decider(snap):
        calls["n"] += 1
        score = 1.0 if calls["n"] % 2 else 0.0
        return DecisionRecord(
            action="a", variables={"price_cents": 1200, "cost_cents": 1000},
            raw={"forced_soft_score": score})

    def _soft_score_fn(components):
        return components.get("forced", 0.5)

    # 用 raw 里带的 forced_soft_score 驱动打分函数，交替给极高/极低分，
    # 均值看似 ok 但方差极大——这正是 §3.1 要拦的那种「偶尔高分」策略
    def _stub_scoring(case, d):
        return {"forced": d.raw["forced_soft_score"]}

    scoring.register("test.stub", _stub_scoring)
    case = _case("commerce.flaky", n_repeats=4)
    suite = _suite(case, baseline_score=0.3, gate_threshold=1.0,
                   variance_ceiling=0.1)
    result = await run_case(case, _flaky_decider, suite,
                            soft_score_fn=_soft_score_fn)
    assert result.score.variance > suite.variance_ceiling
    assert result.passed is False


async def test_run_suite_include_held_out_toggle():
    scoring.register("test.stub",
                     lambda case, d: {"self_consistency": 1.0,
                                      "action_efficiency": 1.0})
    cases = [_case(f"commerce.case{i}", n_repeats=1) for i in range(20)]
    suite = _suite(*cases, baseline_score=0.5, gate_threshold=1.0,
                  held_out_ratio=0.3)

    visible_only = await run_suite(suite, _good_decider,
                                   include_held_out=False)
    assert all(not r.held_out for r in visible_only.results)
    assert len(visible_only.results) < 20

    full = await run_suite(suite, _good_decider, include_held_out=True)
    assert len(full.results) == 20
    assert len(full.held_out) > 0
    assert full.gate_passed is True
    assert full.pass_rate == 1.0


def test_scoring_registry_unknown_raises():
    with pytest.raises(KeyError, match="no scoring function"):
        scoring.get("does.not.exist")
