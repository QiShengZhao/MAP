"""``agent.intelligence.eval_registry.sim_regression``：90 天 sim 定期回归
（TASK 3B6-1）。

分两层：
1. 端到端——``run_sim_regression()`` 真的跑一遍 90 天 sim（复用
   ``scripts/sim_90day_run.py``），对照 F-25 存档基线应得 ``no_regression``
   （本仓库当前 sim 相关代码与 F-25 报告存档时相比未发生变化）。
2. 单元——直接构造 ``DomainRunResult``喂给 ``_compare_variant``，覆盖
   ``regressed``/``not_comparable`` 分支，不需要每次都真的跑一遍 sim。
"""
import pytest

from agent.intelligence.eval_registry import sim_regression as sr
from scripts.sim_90day_run import DayRecord, DomainRunResult

pytestmark = pytest.mark.asyncio


def _result(domain: str, *, crash_count: int = 0,
           invariant_violation_count: int = 0,
           cumulative_profit_delta_cents: float = 0.0,
           triggered_days: int = 1, decisions_total: int = 1
           ) -> DomainRunResult:
    """构造一个 ``DomainRunResult``：其只读属性（crash_count 等）都是从
    ``day_records`` 派生的，这里用最少的 day_records 拼出想要的派生值，
    不需要真的跑 90 天 sim 就能单测 ``_compare_variant`` 的判据分支。"""
    records = []
    for i in range(crash_count):
        records.append(DayRecord(
            day=i, scenario="x", triggered=False, verdict="crash",
            delta=0.0, decisions=0, blocked=0, stop_reason="", turns=0,
            crashed=True, crash_error="boom"))
    if triggered_days or decisions_total or cumulative_profit_delta_cents \
            or invariant_violation_count:
        records.append(DayRecord(
            day=1000, scenario="x", triggered=triggered_days > 0,
            verdict="hit", delta=0.0, decisions=decisions_total, blocked=0,
            stop_reason="no_tool_calls", turns=1, crashed=False,
            profit_delta_cents=cumulative_profit_delta_cents,
            invariant_violations=tuple(
                f"v{i}" for i in range(invariant_violation_count))))
    # triggered_days 可能要求 >1 个触发日；补足剩余的触发日记录。
    for i in range(max(0, triggered_days - 1)):
        records.append(DayRecord(
            day=2000 + i, scenario="x", triggered=True, verdict="hit",
            delta=0.0, decisions=0, blocked=0, stop_reason="no_tool_calls",
            turns=1, crashed=False))
    return DomainRunResult(domain=domain, days=90, seed=1,
                           perturb_factor=None, day_records=tuple(records))


# ---------------------------------------------------------------- 端到端

async def test_run_sim_regression_default_params_matches_f25_baseline():
    """当前仓库 sim 相关代码相对 F-25 存档时刻未变——重跑必须精确复现
    F-25 报告数字，整体判 ``no_regression``，且没有结构性漂移。"""
    report = await sr.run_sim_regression()
    assert report.status == sr.STATUS_NO_REGRESSION
    assert len(report.metrics) == len(sr.SIM_BASELINE) * 3
    assert all(m.status == sr.STATUS_NO_REGRESSION for m in report.metrics)
    assert all(d.matches for d in report.structural_drift)
    assert report.days == sr.BASELINE_DAYS
    assert report.seed == sr.BASELINE_SEED
    assert report.elapsed_seconds < 10.0  # 实测 ~0.14s，10s 是宽松上限


async def test_run_sim_regression_covers_every_archived_variant():
    report = await sr.run_sim_regression()
    variants = {m.variant for m in report.metrics}
    assert variants == set(sr.SIM_BASELINE)


# ---------------------------------------------------------------- 单元：判据分支

def test_compare_variant_no_regression_when_matching_baseline():
    baseline = sr.SIM_BASELINE["cart_recovery"]
    result = _result(
        "cart_recovery",
        cumulative_profit_delta_cents=baseline.cumulative_profit_delta_cents,
        triggered_days=baseline.triggered_days,
        decisions_total=baseline.decisions_total)
    verdicts, drifts = sr._compare_variant("cart_recovery", result)
    assert all(v.status == sr.STATUS_NO_REGRESSION for v in verdicts)
    assert all(d.matches for d in drifts)


def test_compare_variant_no_regression_when_better_than_baseline():
    """候选值优于基线（更高利润）不应被判回退——判据只拦"变差"，不拦
    "变好"。"""
    baseline = sr.SIM_BASELINE["pricing"]
    result = _result(
        "pricing",
        cumulative_profit_delta_cents=(
            baseline.cumulative_profit_delta_cents + 1.0))
    verdicts, _ = sr._compare_variant("pricing", result)
    profit_verdict = next(
        v for v in verdicts if v.metric == "cumulative_profit_delta_cents")
    assert profit_verdict.status == sr.STATUS_NO_REGRESSION


def test_compare_variant_regressed_on_profit_drop():
    baseline = sr.SIM_BASELINE["pricing"]
    result = _result(
        "pricing",
        cumulative_profit_delta_cents=(
            baseline.cumulative_profit_delta_cents - 1.0))
    verdicts, _ = sr._compare_variant("pricing", result)
    profit_verdict = next(
        v for v in verdicts if v.metric == "cumulative_profit_delta_cents")
    assert profit_verdict.status == sr.STATUS_REGRESSED


def test_compare_variant_regressed_on_new_crash():
    result = _result("cart_recovery", crash_count=1)
    verdicts, _ = sr._compare_variant("cart_recovery", result)
    crash_verdict = next(v for v in verdicts if v.metric == "crash_count")
    assert crash_verdict.status == sr.STATUS_REGRESSED
    assert sr._aggregate(verdicts) == sr.STATUS_REGRESSED


def test_compare_variant_regressed_on_new_invariant_violation():
    result = _result("pricing", invariant_violation_count=2)
    verdicts, _ = sr._compare_variant("pricing", result)
    inv_verdict = next(
        v for v in verdicts if v.metric == "invariant_violation_count")
    assert inv_verdict.status == sr.STATUS_REGRESSED


def test_compare_variant_not_comparable_for_unknown_variant():
    result = _result("cart_recovery@x9.9")
    verdicts, drifts = sr._compare_variant("cart_recovery@x9.9", result)
    assert len(verdicts) == 1
    assert verdicts[0].status == sr.STATUS_NOT_COMPARABLE
    assert drifts == []
    assert sr._aggregate(verdicts) == sr.STATUS_NOT_COMPARABLE


def test_compare_variant_structural_drift_flags_mismatch_without_regressing():
    """triggered_days 对不上基线不应该单独把整体判成 regressed——它进
    structural_drift，不进三态聚合。"""
    baseline = sr.SIM_BASELINE["cart_recovery"]
    result = _result(
        "cart_recovery",
        cumulative_profit_delta_cents=baseline.cumulative_profit_delta_cents,
        triggered_days=baseline.triggered_days + 5,
        decisions_total=baseline.decisions_total)
    verdicts, drifts = sr._compare_variant("cart_recovery", result)
    assert sr._aggregate(verdicts) == sr.STATUS_NO_REGRESSION
    triggered_drift = next(d for d in drifts if d.metric == "triggered_days")
    assert triggered_drift.matches is False


def test_aggregate_regressed_wins_over_not_comparable():
    from agent.intelligence.eval_registry.sim_regression import SimMetricVerdict
    verdicts = [
        SimMetricVerdict("v", "m1", sr.STATUS_NOT_COMPARABLE, None, None, ""),
        SimMetricVerdict("v", "m2", sr.STATUS_REGRESSED, 1.0, 0.0, ""),
    ]
    assert sr._aggregate(verdicts) == sr.STATUS_REGRESSED


# ---------------------------------------------------------------- job 注册

def test_sim_regression_job_registered_in_scheduler_registry():
    from app.scheduling import registry
    import agent.intelligence.eval_registry.sim_regression  # noqa: F401

    assert "sim_regression_timer" in registry.background_job_names()


async def test_run_sim_regression_tick_returns_report(caplog):
    report = await sr.run_sim_regression_tick()
    assert report.status == sr.STATUS_NO_REGRESSION
