"""3G1-1/3G1-2 continuous-training orchestration contracts."""

from datetime import datetime, timedelta, timezone

import pytest

from agent.intelligence.continuous.training import (
    ApprovalEvidence,
    ContinuousTrainingError,
    ContinuousTrainingService,
    STAGES,
    TriggerEvent,
)


BASE = datetime(2026, 8, 24, 12, 0, tzinfo=timezone.utc)


class FakeClock:
    def __init__(self, now=BASE):
        self.now = now

    def __call__(self):
        return self.now


def _approval(**overrides):
    value = dict(
        tenant_id="tenant-a", env="prod", task_key="tool-routing", task_version=3,
        approved_by="reviewer-1", approved_at=BASE,
        role="human_reviewer", granted=True,
        reason="approved for controlled evaluation", proposal_ref="change-1")
    value.update(overrides)
    return ApprovalEvidence(**value)


def _approval_checker(event, evidence):
    return (
        evidence.tenant_id == event.tenant_id
        and evidence.env == event.env
        and evidence.task_key == event.task_key
        and evidence.task_version == event.task_version
        and evidence.role == "human_reviewer"
        and evidence.granted is True
        and evidence.proposal_ref.startswith("change-")
    )


def _event(**overrides):
    value = dict(
        event_id="event-1", tenant_id="tenant-a", env="prod",
        task_key="tool-routing", task_version=3, trigger="manual",
        occurred_at=BASE, approval=_approval())
    value.update(overrides)
    if "approval" not in overrides:
        value["approval"] = _approval(
            tenant_id=value["tenant_id"], env=value["env"],
            task_key=value["task_key"], task_version=value["task_version"])
    return TriggerEvent(**value)


def _adapters(calls, *, quality=True, reject_stage=None):
    adapters = {}
    for stage in STAGES:
        def adapter(*, stage=stage, **_kwargs):
            calls.append(stage)
            if stage == "quality_gate":
                return {"passed": quality}
            if stage == reject_stage:
                return {"passed": False}
            return {"passed": True, "stage": stage}
        adapters[stage] = adapter
    return adapters


def _service(calls, *, clock=None, **kwargs):
    clock = clock or FakeClock()
    service = ContinuousTrainingService(
        adapters=_adapters(calls, quality=kwargs.pop("quality", True),
                           reject_stage=kwargs.pop("reject_stage", None)),
        approval_checker=_approval_checker, clock=clock, **kwargs)
    service.test_clock = clock
    return service


@pytest.mark.asyncio
@pytest.mark.parametrize("trigger", ["manual", "scheduled", "threshold", "drift", "performance"])
async def test_all_trigger_kinds_share_one_adapter_path(trigger):
    calls = []
    service = _service(calls, enabled=True)
    report = await service.run(_event(trigger=trigger, event_id=f"{trigger}-1"))
    assert report.status == "completed"
    assert [stage.stage for stage in report.stages] == list(STAGES)
    assert calls == list(STAGES)
    assert report.job is not None
    assert report.job.lineage["trigger_event_id"] == f"{trigger}-1"


@pytest.mark.parametrize("trigger", ["", "automatic", "eval", "DRIFT"])
def test_unknown_trigger_fails_loud(trigger):
    with pytest.raises(ContinuousTrainingError, match="trigger"):
        _event(trigger=trigger)


@pytest.mark.parametrize("env", ["staging", "", "production"])
def test_env_is_closed_set_and_sim_prod_cannot_be_mixed(env):
    with pytest.raises(ContinuousTrainingError, match="env"):
        _event(env=env)


@pytest.mark.asyncio
async def test_quality_gate_failure_stops_before_training_job_and_quota():
    calls = []
    service = _service(calls, enabled=True, quality=False, weekly_quota=1)
    report = await service.run(_event())
    assert report.status == "quality_rejected"
    assert report.job is None
    assert report.fail_closed is True  # explicit rejection is a safe stop
    assert calls == ["data_window", "dataset_build", "quality_gate"]

    # A quality rejection did not start a training job or consume quota.
    service.test_clock.now = BASE + timedelta(minutes=16)
    second = await service.run(_event(event_id="event-2", occurred_at=BASE + timedelta(minutes=16)))
    assert second.status == "quality_rejected"


@pytest.mark.asyncio
async def test_approval_is_required_before_first_write_stage():
    calls = []
    service = _service(calls, enabled=True)
    report = await service.run(_event(approval=None))
    assert report.status == "awaiting_approval"
    assert report.job is None
    assert report.error_code == "approval_required_before_training"
    assert calls == ["data_window", "dataset_build", "quality_gate"]

    # A repair with valid evidence is retryable; the pending result is not
    # treated as a dedupe record.
    approved = await service.run(_event(event_id="event-2"))
    assert approved.status == "completed"

    with pytest.raises(ContinuousTrainingError, match="ApprovalEvidence"):
        _event(approval={"approved": True})


@pytest.mark.asyncio
async def test_approval_is_scope_bound_and_authority_checked_before_training():
    calls = []
    checks = []

    def deny(event, evidence):
        checks.append((event, evidence))
        return False

    service = ContinuousTrainingService(
        adapters=_adapters(calls), approval_checker=deny,
        clock=FakeClock(), enabled=True)
    report = await service.run(_event(approval=_approval(proposal_ref="fake-ref")))
    assert report.status == "approval_rejected"
    assert report.error_code == "approval_not_authorized"
    assert checks and checks[0][0].event_id == "event-1"
    assert calls == ["data_window", "dataset_build", "quality_gate"]

    mismatch = await service.run(_event(
        event_id="event-2", approval=_approval(tenant_id="other-tenant")))
    assert mismatch.status == "approval_rejected"
    assert mismatch.error_code == "approval_scope_mismatch"
    assert len(checks) == 1

    with pytest.raises(ContinuousTrainingError, match="role"):
        _approval(role="automation")
    with pytest.raises(ContinuousTrainingError, match="granted"):
        _approval(granted=False)


@pytest.mark.asyncio
async def test_stage_failure_is_fail_closed_and_never_runs_later_stages():
    calls = []
    service = _service(calls, enabled=True, reject_stage="model_eval")
    report = await service.run(_event())
    assert report.status == "failed"
    assert report.fail_closed is True
    assert report.failed_stage == "model_eval"
    assert report.error_code == "stage_rejected:model_eval"
    assert calls == ["data_window", "dataset_build", "quality_gate",
                     "training", "model_eval"]
    assert "shadow" not in calls and "production" not in calls


@pytest.mark.asyncio
async def test_dedupe_window_uses_scope_not_event_id_and_preserves_lineage():
    calls = []
    service = _service(
        calls, enabled=True,
        dedupe_window=timedelta(minutes=15), weekly_quota=4)
    first = await service.run(_event(event_id="event-1"))
    duplicate = await service.run(_event(
        event_id="event-2", occurred_at=BASE + timedelta(minutes=5)))
    other_task = await service.run(_event(
        event_id="event-3", task_key="planning", occurred_at=BASE + timedelta(minutes=5)))
    other_env = await service.run(_event(
        event_id="event-4", env="sim", occurred_at=BASE + timedelta(minutes=5)))
    assert first.status == duplicate.status == "completed"
    assert duplicate.deduplicated is True
    assert duplicate.job.job_id == first.job.job_id
    assert duplicate.event.event_id == "event-2"
    assert other_task.deduplicated is False
    assert other_env.deduplicated is False
    # The sim run safely completes after shadow without canary/production.
    assert len(calls) == len(STAGES) * 2 + STAGES.index("canary")


@pytest.mark.asyncio
async def test_sim_scope_cannot_enter_canary_or_production():
    calls = []
    service = _service(calls, enabled=True)
    report = await service.run(_event(env="sim"))
    assert report.status == "completed_shadow"
    assert report.fail_closed is False
    assert report.error_code is None
    assert report.failed_stage is None
    assert report.job is not None and report.job.status == "shadow"
    assert calls == ["data_window", "dataset_build", "quality_gate",
                     "training", "model_eval", "shadow"]


@pytest.mark.asyncio
async def test_interval_and_weekly_quota_throttle_new_training_starts():
    calls = []
    service = _service(
        calls, enabled=True,
        dedupe_window=timedelta(minutes=1), observation_window=timedelta(hours=1),
        weekly_quota=2)
    first = await service.run(_event(event_id="one"))
    service.test_clock.now = BASE + timedelta(hours=1, minutes=30)
    too_soon = await service.run(_event(
        event_id="two", occurred_at=BASE + timedelta(hours=1, minutes=30)))
    service.test_clock.now = BASE + timedelta(hours=2)
    second = await service.run(_event(
        event_id="three", occurred_at=BASE + timedelta(hours=2)))
    service.test_clock.now = BASE + timedelta(hours=3)
    quota = await service.run(_event(
        event_id="four", occurred_at=BASE + timedelta(hours=3)))
    assert first.status == "completed"
    assert too_soon.status == "throttled"
    assert too_soon.error_code == "retrain_interval_not_ready"
    assert second.status == "completed"
    assert quota.status == "throttled"
    assert quota.error_code == "weekly_quota_exceeded"
    assert len(calls) == len(STAGES) * 2


@pytest.mark.asyncio
async def test_throttle_state_isolated_by_task_version():
    calls = []
    service = _service(
        calls, enabled=True,
        dedupe_window=timedelta(minutes=1), observation_window=timedelta(hours=1),
        weekly_quota=1)
    first = await service.run(_event(event_id="v3-first", task_version=3))
    service.test_clock.now = BASE + timedelta(minutes=30)
    next_version = await service.run(_event(
        event_id="v4-first", task_version=4,
        occurred_at=BASE + timedelta(minutes=30)))
    assert first.status == "completed"
    assert next_version.status == "completed"
    assert len(calls) == len(STAGES) * 2


@pytest.mark.asyncio
async def test_pacing_uses_authoritative_clock_not_event_occurred_at():
    calls = []
    clock = FakeClock()
    service = _service(
        calls, clock=clock, enabled=True, dedupe_window=timedelta(0),
        observation_window=timedelta(hours=1), weekly_quota=2)
    first = await service.run(_event(event_id="clock-1"))
    clock.now = BASE + timedelta(minutes=30)
    second = await service.run(_event(event_id="clock-2", occurred_at=BASE))
    assert first.status == "completed"
    assert second.status == "throttled"
    assert second.error_code == "retrain_interval_not_ready"


@pytest.mark.asyncio
async def test_obviously_future_event_is_rejected():
    service = _service([], enabled=True)
    with pytest.raises(ContinuousTrainingError, match="future"):
        await service.run(_event(occurred_at=BASE + timedelta(days=1)))


@pytest.mark.asyncio
async def test_default_disabled_rejects_new_task_without_cancelling_completed_task():
    calls = []
    service = _service(calls, enabled=True)
    started = await service.run(_event(event_id="started"))
    assert started.status == "completed"
    service.enabled = False
    service.test_clock.now = BASE + timedelta(days=1)
    rejected = await service.run(_event(
        event_id="new", occurred_at=BASE + timedelta(days=1)))
    assert rejected.status == "disabled"
    assert rejected.error_code == "continuous_training_disabled"
    assert started.status == "completed"
    assert len(calls) == len(STAGES)


@pytest.mark.asyncio
async def test_adapter_exceptions_are_stable_error_codes_without_exception_text():
    calls = []

    def secret_error(**_kwargs):
        raise RuntimeError("authorization Bearer super-secret-token")

    adapters = _adapters(calls)
    adapters["data_window"] = secret_error
    service = ContinuousTrainingService(
        adapters=adapters, approval_checker=_approval_checker,
        clock=FakeClock(), enabled=True)
    report = await service.run(_event())
    assert report.status == "failed"
    assert report.error_code == "adapter_failed:data_window"
    assert "secret" not in str(report.as_dict()).lower()


@pytest.mark.asyncio
async def test_stage_outputs_are_recursively_redacted_before_evidence():
    calls = []
    adapters = _adapters(calls)
    adapters["data_window"] = lambda **_kwargs: {
        "passed": True,
        "nested": {"password": "pw-value", "token": "tok-value"},
        "message": "Bearer very-secret-value",
    }
    service = ContinuousTrainingService(
        adapters=adapters, approval_checker=_approval_checker,
        clock=FakeClock(), enabled=True)
    report = await service.run(_event())
    rendered = str(report.as_dict())
    assert report.status == "completed"
    assert "pw-value" not in rendered
    assert "tok-value" not in rendered
    assert "very-secret-value" not in rendered
    assert "[REDACTED]" in rendered
