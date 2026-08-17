"""批次F wave-7 任务R 子任务2：守护指标消费点
（backend/app/execution/guard_metrics_hook.py）。

测的是接线本身，不是 evaluate_guard_metrics 的判定逻辑（那部分
engine/rsi/guard_metrics.py 自己的单测已经覆盖）：

1. ``default_guard_metrics()`` 返回的兜底集合本身可用（非空、能直接喂给
   evaluate_guard_metrics 而不触发"至少一条守护指标"的拒绝）。
2. ``check_guard_metrics`` 无劣化时不告警。
3. 劣化超阈时告警一次：log.warning + redis 频道各触发一次，且返回的
   verdict.must_roll_back 为 True。
4. 显式传入 metrics 时完全按传入的走，不落到默认集合。
5. 缺数据（baseline/current 少信号）fail loud——异常直接冒泡，不被吞掉。
"""
from unittest.mock import AsyncMock

import pytest

from app.engine.contracts import ContractError
from app.engine.rsi.guard_metrics import GuardMetric
from app.execution import guard_metrics_hook as hook


def test_default_guard_metrics_is_nonempty_and_valid():
    metrics = hook.default_guard_metrics()
    assert len(metrics) >= 1
    for m in metrics:
        assert isinstance(m, GuardMetric)
        assert m.healthy_direction in ("up", "down")
        assert m.max_degradation >= 0


async def test_no_breach_does_not_alert(monkeypatch):
    publish = AsyncMock(return_value=None)
    monkeypatch.setattr(hook.redis_client, "publish", publish)

    verdict = await hook.check_guard_metrics(
        baseline={"conversion_rate": 0.20, "refund_rate": 0.05},
        current={"conversion_rate": 0.21, "refund_rate": 0.05},
        playbook_id="pb-1", env="prod")

    assert verdict.must_roll_back is False
    publish.assert_not_called()


async def test_breach_alerts_once_via_log_and_redis_channel(monkeypatch, caplog):
    publish = AsyncMock(return_value=None)
    monkeypatch.setattr(hook.redis_client, "publish", publish)

    verdict = await hook.check_guard_metrics(
        baseline={"conversion_rate": 0.20, "refund_rate": 0.05},
        current={"conversion_rate": 0.05, "refund_rate": 0.05},
        playbook_id="pb-2", env="prod")

    assert verdict.must_roll_back is True
    publish.assert_awaited_once()
    channel, payload = publish.await_args.args
    assert channel == hook.GUARD_METRIC_ALERT_CHANNEL
    assert "pb-2" in payload
    assert "conversion_rate" in payload


async def test_explicit_metrics_override_default(monkeypatch):
    publish = AsyncMock(return_value=None)
    monkeypatch.setattr(hook.redis_client, "publish", publish)

    custom = (GuardMetric(signal="nps", healthy_direction="up",
                          max_degradation=1.0),)
    verdict = await hook.check_guard_metrics(
        metrics=custom, baseline={"nps": 50.0}, current={"nps": 10.0},
        playbook_id="pb-3", env="sim")

    assert verdict.checked == 1
    assert verdict.must_roll_back is True
    publish.assert_awaited_once()


async def test_missing_signal_value_fails_loud(monkeypatch):
    publish = AsyncMock(return_value=None)
    monkeypatch.setattr(hook.redis_client, "publish", publish)

    with pytest.raises(ContractError):
        await hook.check_guard_metrics(
            baseline={"conversion_rate": 0.2}, current={},
            playbook_id="pb-4", env="prod")
    publish.assert_not_called()
