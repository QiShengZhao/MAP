"""3G0-1 continuous suite evaluation contracts."""

from datetime import datetime, timedelta, timezone

import pytest

from agent.intelligence.continuous.eval import (
    BaselineDecision,
    ContinuousEvalError,
    ContinuousEvalService,
    EvaluationOutput,
    TriggerEvent,
)


BASE = datetime(2026, 8, 24, 12, 0, tzinfo=timezone.utc)


class FakeClock:
    def __init__(self, now=BASE):
        self.now = now

    def __call__(self):
        return self.now


def _event(**overrides):
    value = dict(
        event_id="tick-1", tenant_id="tenant-a", env="sim",
        suite_key="tool-policy", suite_version=2, trigger="scheduled",
        occurred_at=BASE)
    value.update(overrides)
    return TriggerEvent(**value)


def _service(*, runner, baseline_repository, alert_sink=None,
             clock=None, **kwargs):
    clock = clock or FakeClock()
    service = ContinuousEvalService(
        runner=runner, baseline_repository=baseline_repository,
        alert_sink=alert_sink, clock=clock, **kwargs)
    service.test_clock = clock
    return service


class _Baseline:
    def __init__(self):
        self.scores = []
        self.comparisons = []
        self.records = []

    async def compare(self, *, event, run, result):
        self.comparisons.append((event, run, result))
        if len(self.scores) < 2:
            return BaselineDecision(
                status="insufficient_baseline", baseline_count=len(self.scores),
                detail="need two gate-pass runs")
        mean = sum(self.scores) / len(self.scores)
        if result.score < mean - .1:
            return BaselineDecision(
                status="regressed", baseline_count=len(self.scores),
                baseline_score=mean, detail="score dropped")
        return BaselineDecision(
            status="no_regression", baseline_count=len(self.scores),
            baseline_score=mean)

    def record(self, *, event, run, result, decision):
        self.records.append((event, run, result, decision))
        self.scores.append(result.score)


@pytest.mark.asyncio
async def test_scheduled_and_drift_triggers_run_with_lineage_and_baseline_write():
    baseline = _Baseline()
    seen = []

    async def runner(event):
        seen.append(event)
        return EvaluationOutput(score=.9, passed=True, sample_count=12,
                                metrics={"quality": .9}, evidence={"fake": True})

    service = _service(
        runner=runner, baseline_repository=baseline,
        alert_sink=lambda alert: seen.append(alert),
        dedupe_window=timedelta(minutes=15))
    first = await service.handle(_event())
    service.test_clock.now = BASE + timedelta(minutes=1)
    drift = await service.handle(_event(
        event_id="drift-1", trigger="drift", drift_kind="quality",
        occurred_at=BASE + timedelta(minutes=1)))
    service.test_clock.now = BASE + timedelta(minutes=16)
    stable = await service.handle(_event(
        event_id="tick-2", occurred_at=BASE + timedelta(minutes=16)))

    assert first.status == "insufficient_baseline"
    assert first.fail_closed is True
    assert first.approved is False
    assert drift.status == "insufficient_baseline"
    assert drift.approved is False
    assert stable.status == "no_regression"
    assert stable.approved is True
    assert len(baseline.records) == 3
    assert first.run.trigger_event_id == "tick-1"
    assert first.result.lineage["trigger_event_id"] == "tick-1"
    assert drift.run.trigger == "drift"
    assert drift.run.env == "sim"
    assert len(seen) == 3  # runner called for all; no alert on any


@pytest.mark.asyncio
async def test_trigger_is_deduplicated_in_window_but_replayed_after_window():
    baseline = _Baseline()
    calls = []

    def runner(event):
        calls.append(event.occurred_at)
        return {"score": .8, "passed": True, "sample_count": 3}

    service = _service(
        runner=runner, baseline_repository=baseline,
        dedupe_window=timedelta(minutes=10))
    first = await service.handle(_event())
    service.test_clock.now = BASE + timedelta(minutes=5)
    duplicate = await service.handle(_event(
        event_id="different-event-id", occurred_at=BASE + timedelta(minutes=5)))
    service.test_clock.now = BASE + timedelta(minutes=11)
    replay = await service.handle(_event(
        occurred_at=BASE + timedelta(minutes=11)))

    assert first.deduplicated is False
    assert duplicate.deduplicated is True
    assert replay.deduplicated is False
    assert len(calls) == 2
    assert duplicate.run.run_id == first.run.run_id
    assert replay.run.run_id != first.run.run_id


@pytest.mark.asyncio
async def test_eval_dedupe_uses_authoritative_clock_and_rejects_future_event():
    baseline = _Baseline()
    calls = []
    clock = FakeClock()
    service = _service(
        runner=lambda event: calls.append(event.event_id) or {
            "score": .8, "passed": True, "sample_count": 3},
        baseline_repository=baseline, clock=clock,
        dedupe_window=timedelta(minutes=10))
    await service.handle(_event(event_id="clock-1"))
    clock.now = BASE + timedelta(minutes=20)
    replay = await service.handle(_event(event_id="clock-2", occurred_at=BASE))
    assert replay.deduplicated is False
    assert calls == ["clock-1", "clock-2"]

    with pytest.raises(ContinuousEvalError, match="future"):
        await service.handle(_event(
            event_id="clock-future", occurred_at=clock.now + timedelta(days=1)))


@pytest.mark.asyncio
async def test_failed_evaluation_alerts_without_baseline_write_and_never_leaks_error():
    baseline = _Baseline()
    alerts = []
    service = _service(
        runner=lambda _event: {"score": .1, "passed": False, "sample_count": 2},
        baseline_repository=baseline, alert_sink=alerts.append)
    report = await service.handle(_event(event_id="eval-failed"))
    assert report.status == "eval_failed"
    assert report.fail_closed is True
    assert report.alert is not None
    assert report.alert.kind == "eval_failure"
    assert report.alert.decision is None
    assert len(alerts) == 1
    assert baseline.comparisons == []
    assert baseline.records == []

    without_sink = _service(
        runner=lambda _event: {"score": .1, "passed": False, "sample_count": 2},
        baseline_repository=_Baseline())
    missing = await without_sink.handle(_event(event_id="eval-failed-no-sink"))
    assert missing.status == "alert_failed"
    assert missing.error == "alert_sink_missing"
    assert missing.fail_closed is True


@pytest.mark.asyncio
async def test_scope_dimensions_prevent_cross_tenant_env_suite_deduplication():
    baseline = _Baseline()
    calls = []
    service = _service(
        runner=lambda event: calls.append(event.scope) or {
            "score": .8, "passed": True, "sample_count": 2},
        baseline_repository=baseline)
    await service.handle(_event())
    other_tenant = await service.handle(_event(tenant_id="tenant-b"))
    other_env = await service.handle(_event(env="prod"))
    other_suite = await service.handle(_event(suite_key="routing-policy"))

    assert other_tenant.deduplicated is False
    assert other_env.deduplicated is False
    assert other_suite.deduplicated is False
    assert len(calls) == 4
    assert {run.tenant_id for _, run, _ in baseline.comparisons} == {
        "tenant-a", "tenant-b"}
    assert {run.env for _, run, _ in baseline.comparisons} == {"sim", "prod"}
    assert {run.suite_key for _, run, _ in baseline.comparisons} == {
        "tool-policy", "routing-policy"}


@pytest.mark.asyncio
async def test_regression_alerts_without_writing_regressed_result_to_baseline():
    baseline = _Baseline()
    alerts = []
    scores = iter((.9, .9, .5))

    async def alert_sink(alert):
        alerts.append(alert)

    service = _service(
        runner=lambda _event: {"score": next(scores), "passed": True, "sample_count": 2},
        baseline_repository=baseline, alert_sink=alert_sink,
        dedupe_window=timedelta(0))
    await service.handle(_event(event_id="base-1"))
    service.test_clock.now = BASE + timedelta(minutes=1)
    await service.handle(_event(event_id="base-2", occurred_at=BASE + timedelta(minutes=1)))
    service.test_clock.now = BASE + timedelta(minutes=2)
    regressed = await service.handle(_event(
        event_id="bad-1", occurred_at=BASE + timedelta(minutes=2)))

    assert regressed.status == "regressed"
    assert regressed.fail_closed is True
    assert regressed.alert is not None
    assert regressed.alert.decision.status == "regressed"
    assert len(alerts) == 1
    assert len(baseline.records) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("trigger", ["manual", "", "DRIFT"])
async def test_unknown_trigger_fails_loud(trigger):
    with pytest.raises(ContinuousEvalError, match="trigger"):
        _event(trigger=trigger)


@pytest.mark.parametrize("env", ["staging", "", "production"])
def test_unknown_env_fails_loud(env):
    with pytest.raises(ContinuousEvalError, match="env"):
        _event(env=env)


def test_drift_requires_kind_and_scope_is_explicit():
    with pytest.raises(ContinuousEvalError, match="drift_kind"):
        _event(trigger="drift", drift_kind="")
    assert _event(tenant_id="tenant-a", env="sim").scope == (
        "tenant-a", "sim", "tool-policy", 2)


@pytest.mark.asyncio
async def test_runner_failure_and_baseline_failure_are_fail_closed_without_alert():
    baseline = _Baseline()
    alerts = []

    async def bad_runner(_event):
        raise RuntimeError("runner unavailable")

    service = _service(
        runner=bad_runner, baseline_repository=baseline,
        alert_sink=alerts.append)
    failed = await service.handle(_event())
    assert failed.status == "failed"
    assert failed.fail_closed is True
    assert baseline.comparisons == []
    assert alerts == []

    def leaking_runner(_event):
        raise RuntimeError("secret=super-secret-token")

    service = _service(
        runner=leaking_runner, baseline_repository=baseline,
        dedupe_window=timedelta(0))
    no_leak = await service.handle(_event(event_id="runner-secret"))
    assert no_leak.error == "runner_failed"
    assert "super-secret-token" not in str(no_leak.as_dict()).lower()

    async def baseline_error(**_kwargs):
        raise RuntimeError("baseline unavailable")

    class BrokenBaseline(_Baseline):
        compare = baseline_error

    service = _service(
        runner=lambda _event: {"score": .9, "passed": True, "sample_count": 1},
        baseline_repository=BrokenBaseline(), alert_sink=alerts.append)
    unavailable = await service.handle(_event(event_id="baseline-error"))
    assert unavailable.status == "baseline_unavailable"
    assert unavailable.fail_closed is True
    assert alerts == []


@pytest.mark.asyncio
async def test_alert_failure_is_fail_closed_and_does_not_write_baseline():
    baseline = _Baseline()
    scores = iter((.9, .9, .5))

    async def broken_alert(_alert):
        raise RuntimeError("alert transport unavailable")

    service = _service(
        runner=lambda _event: {"score": next(scores), "passed": True, "sample_count": 2},
        baseline_repository=baseline, alert_sink=broken_alert,
        dedupe_window=timedelta(0))
    await service.handle(_event(event_id="alert-base-1"))
    service.test_clock.now = BASE + timedelta(minutes=1)
    await service.handle(_event(event_id="alert-base-2", occurred_at=BASE + timedelta(minutes=1)))
    service.test_clock.now = BASE + timedelta(minutes=2)
    failed_alert = await service.handle(_event(
        event_id="alert-bad", occurred_at=BASE + timedelta(minutes=2)))

    assert failed_alert.status == "alert_failed"
    assert failed_alert.fail_closed is True
    assert failed_alert.alert is not None
    assert len(baseline.records) == 2


@pytest.mark.asyncio
async def test_malformed_runner_output_and_invalid_baseline_status_fail_closed():
    baseline = _Baseline()
    service = _service(
        runner=lambda _event: {"score": "not-a-number", "passed": True, "sample_count": 1},
        baseline_repository=baseline)
    malformed = await service.handle(_event())
    assert malformed.status == "failed"
    assert malformed.fail_closed is True

    class InvalidBaseline(_Baseline):
        def compare(self, **_kwargs):
            return {"status": "unknown"}

    service = _service(
        runner=lambda _event: {"score": .9, "passed": True, "sample_count": 1},
        baseline_repository=InvalidBaseline())
    invalid = await service.handle(_event(event_id="invalid-baseline"))
    assert invalid.status == "baseline_unavailable"
    assert invalid.fail_closed is True
