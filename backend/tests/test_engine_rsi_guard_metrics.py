"""engine/rsi/guard_metrics.py：守护指标回滚（plan.md §6「回滚生效 100%，须有测试」）。"""
import pytest

from agent.engine.contracts import ContractError
from agent.engine.rsi.guard import ProtectedResource
from agent.engine.rsi.guard_metrics import (GuardMetric, evaluate_guard_metrics)

CONVERSION = GuardMetric(signal="alpha.metric.conversion",
                         healthy_direction="up", max_degradation=0.02)
REFUND_RATE = GuardMetric(signal="alpha.metric.refund_rate",
                          healthy_direction="down", max_degradation=0.01)


def test_no_degradation_no_rollback():
    verdict = evaluate_guard_metrics(
        [CONVERSION, REFUND_RATE],
        baseline={"alpha.metric.conversion": 0.10,
                  "alpha.metric.refund_rate": 0.05},
        current={"alpha.metric.conversion": 0.11,
                 "alpha.metric.refund_rate": 0.04})
    assert not verdict.must_roll_back
    assert verdict.checked == 2


def test_degradation_within_tolerance_no_rollback():
    verdict = evaluate_guard_metrics(
        [CONVERSION],
        baseline={"alpha.metric.conversion": 0.10},
        current={"alpha.metric.conversion": 0.085})   # 跌 0.015 < 0.02
    assert not verdict.must_roll_back


def test_any_single_breach_forces_rollback():
    """一条红线越过即回滚——不存在别的指标「扯平」。"""
    verdict = evaluate_guard_metrics(
        [CONVERSION, REFUND_RATE],
        baseline={"alpha.metric.conversion": 0.10,
                  "alpha.metric.refund_rate": 0.05},
        current={"alpha.metric.conversion": 0.20,     # 大涨
                 "alpha.metric.refund_rate": 0.08})   # 但退款率劣化 0.03 > 0.01
    assert verdict.must_roll_back
    [breach] = verdict.breaches
    assert breach.signal == "alpha.metric.refund_rate"
    assert breach.degradation == pytest.approx(0.03)


def test_healthy_down_direction_degrades_upward():
    verdict = evaluate_guard_metrics(
        [REFUND_RATE],
        baseline={"alpha.metric.refund_rate": 0.05},
        current={"alpha.metric.refund_rate": 0.02})   # 退款率下降 = 变好
    assert not verdict.must_roll_back


def test_zero_tolerance_metric():
    strict = GuardMetric(signal="alpha.metric.nps",
                         healthy_direction="up", max_degradation=0.0)
    verdict = evaluate_guard_metrics(
        [strict],
        baseline={"alpha.metric.nps": 50.0},
        current={"alpha.metric.nps": 49.9})
    assert verdict.must_roll_back


def test_missing_value_fails_loud():
    """缺数据绝不当「没劣化」——失效的护栏必须被看见。"""
    with pytest.raises(ContractError, match="no .*value"):
        evaluate_guard_metrics(
            [CONVERSION],
            baseline={"alpha.metric.conversion": 0.10},
            current={})


def test_empty_metric_set_is_a_config_error():
    with pytest.raises(ContractError, match="at least one guard metric"):
        evaluate_guard_metrics([], baseline={}, current={})


def test_bad_declarations_rejected():
    with pytest.raises(ContractError, match="max_degradation"):
        GuardMetric(signal="alpha.metric.x", healthy_direction="up",
                    max_degradation=-0.1)
    with pytest.raises(ContractError, match="healthy_direction"):
        GuardMetric(signal="alpha.metric.x", healthy_direction="sideways",
                    max_degradation=0.1)


def test_guard_metrics_are_lx_protected():
    """守护指标声明本身是 L-X 资源——RSI 不得抬高自己的红线。"""
    assert ProtectedResource.GUARD_METRICS.value == "guard_metrics"
    assert ProtectedResource.PACING_RULES.value == "pacing_rules"
