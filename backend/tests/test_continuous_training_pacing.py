"""3G1-2 restart-safe pacing authority tests."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import fakeredis.aioredis
import pytest

from agent.intelligence.continuous.training import (
    ApprovalEvidence,
    ContinuousTrainingReport,
    ContinuousTrainingService,
    InMemoryPacingLedger,
    PacingDecision,
    RedisPacingLedger,
    STAGES,
    TriggerEvent,
)


BASE = datetime(2026, 8, 24, 12, 0, tzinfo=timezone.utc)


class Clock:
    def __init__(self, now: datetime = BASE):
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def _approval(*, task_key: str = "secret-task", task_version: int = 1):
    return ApprovalEvidence(
        tenant_id="tenant-a", env="prod", task_key=task_key,
        task_version=task_version, approved_by="reviewer",
        role="human_reviewer", granted=True, approved_at=BASE,
        reason="approval reason must not enter Redis",
        proposal_ref="approval-reference-must-not-enter-Redis",
    )


def _event(*, event_id: str, trigger: str = "manual",
           task_key: str = "secret-task", task_version: int = 1,
           occurred_at: datetime = BASE) -> TriggerEvent:
    return TriggerEvent(
        event_id=event_id, tenant_id="tenant-a", env="prod",
        task_key=task_key, task_version=task_version, trigger=trigger,
        occurred_at=occurred_at, approval=_approval(
            task_key=task_key, task_version=task_version))


def _checker(event, evidence):
    return evidence.tenant_id == event.tenant_id and evidence.task_key == event.task_key


def _adapters(calls: list[str], *, sensitive: bool = False):
    adapters = {}
    for stage in STAGES:
        async def adapter(*, stage=stage, **_kwargs):
            calls.append(stage)
            await asyncio.sleep(0)
            output = {"passed": True, "stage": stage}
            if sensitive:
                output["stage_output_token"] = "stage-output-secret"
            return output
        adapters[stage] = adapter
    return adapters


def _service(calls, *, ledger, clock, **kwargs):
    return ContinuousTrainingService(
        adapters=_adapters(calls, sensitive=kwargs.pop("sensitive", False)),
        approval_checker=_checker, clock=clock, enabled=True,
        pacing_ledger=ledger, **kwargs)


@pytest.mark.asyncio
async def test_shared_ledger_survives_service_restart_for_dedupe_and_minimal_snapshot():
    ledger = InMemoryPacingLedger()
    clock = Clock()
    first_calls: list[str] = []
    second_calls: list[str] = []
    first = await _service(first_calls, ledger=ledger, clock=clock).run(
        _event(event_id="first"))
    restarted = await _service(second_calls, ledger=ledger, clock=Clock()).run(
        _event(event_id="second"))
    assert first.status == "completed"
    assert restarted.deduplicated is True
    assert restarted.job is not None and restarted.job.job_id == first.job.job_id
    assert second_calls == []


@pytest.mark.asyncio
async def test_interval_and_weekly_quota_are_shared_across_triggers_but_scope_isolated():
    ledger = InMemoryPacingLedger()
    clock = Clock()
    calls: list[str] = []
    kwargs = dict(ledger=ledger, clock=clock, dedupe_window=timedelta(0),
                  observation_window=timedelta(hours=1), weekly_quota=2)
    assert (await _service(calls, **kwargs).run(_event(event_id="one"))).status == "completed"

    clock.now = BASE + timedelta(minutes=30)
    too_soon = await _service(calls, **kwargs).run(_event(
        event_id="two", trigger="scheduled", occurred_at=clock.now))
    assert too_soon.error_code == "retrain_interval_not_ready"

    clock.now = BASE + timedelta(hours=2)
    assert (await _service(calls, **kwargs).run(_event(
        event_id="three", trigger="scheduled", occurred_at=clock.now))).status == "completed"
    clock.now = BASE + timedelta(hours=3)
    over_quota = await _service(calls, **kwargs).run(_event(
        event_id="four", trigger="drift", occurred_at=clock.now))
    assert over_quota.error_code == "weekly_quota_exceeded"

    isolated = await _service(calls, **kwargs).run(_event(
        event_id="other-task", trigger="drift", task_key="other-task",
        occurred_at=clock.now))
    assert isolated.status == "completed"

    version = await _service(calls, **kwargs).run(_event(
        event_id="other-version", trigger="drift", task_version=2,
        occurred_at=clock.now))
    assert version.status == "completed"


@pytest.mark.asyncio
async def test_concurrent_services_obtain_only_one_training_lease():
    ledger = InMemoryPacingLedger()
    calls_a: list[str] = []
    calls_b: list[str] = []
    services = (
        _service(calls_a, ledger=ledger, clock=Clock(), dedupe_window=timedelta(minutes=15)),
        _service(calls_b, ledger=ledger, clock=Clock(), dedupe_window=timedelta(minutes=15)),
    )
    results = await asyncio.gather(
        services[0].run(_event(event_id="concurrent-a")),
        services[1].run(_event(event_id="concurrent-b")),
    )
    assert sum(result.status == "completed" for result in results) == 1
    assert sum(result.deduplicated for result in results) == 1
    assert sum(calls.count("training") for calls in (calls_a, calls_b)) == 1


class RecordingRedis:
    def __init__(self):
        self.inner = fakeredis.aioredis.FakeRedis(decode_responses=True)
        self.eval_calls: list[tuple] = []

    async def get(self, key):
        return await self.inner.get(key)

    async def eval(self, *args):
        self.eval_calls.append(args)
        return await self.inner.eval(*args)

    async def keys(self, pattern):
        return await self.inner.keys(pattern)

    async def type(self, key):
        return await self.inner.type(key)


@pytest.mark.asyncio
async def test_redis_lua_path_hashes_keys_and_stores_only_minimal_snapshot():
    redis = RecordingRedis()
    ledger = RedisPacingLedger(redis)
    calls: list[str] = []
    service = _service(calls, ledger=ledger, clock=Clock(), sensitive=True)
    first = await service.run(_event(event_id="redis-first"))
    duplicate = await _service([], ledger=RedisPacingLedger(redis), clock=Clock()).run(
        _event(event_id="redis-duplicate"))
    assert first.status == "completed"
    assert duplicate.deduplicated is True
    assert duplicate.job is not None and duplicate.job.job_id == first.job.job_id

    raw = "secret-task"
    assert redis.eval_calls
    assert raw not in repr(redis.eval_calls)
    for key in await redis.keys("*"):
        assert raw not in key
        if await redis.type(key) == "string":
            value = await redis.get(key)
            assert raw not in (value or "")
            assert "approval reason" not in (value or "")
            assert "approval-reference" not in (value or "")
            assert "stage-output-secret" not in (value or "")


@pytest.mark.asyncio
async def test_redis_lua_reservation_is_atomic_across_independent_ledgers():
    redis = RecordingRedis()
    ledger_a = RedisPacingLedger(redis)
    ledger_b = RedisPacingLedger(redis)
    calls_a: list[str] = []
    calls_b: list[str] = []
    service_a = _service(calls_a, ledger=ledger_a, clock=Clock())
    service_b = _service(calls_b, ledger=ledger_b, clock=Clock())
    results = await asyncio.gather(
        service_a.run(_event(event_id="redis-race-a")),
        service_b.run(_event(event_id="redis-race-b")),
    )
    assert sum(result.status == "completed" for result in results) == 1
    assert sum(result.deduplicated for result in results) == 1
    assert sum(calls.count("training") for calls in (calls_a, calls_b)) == 1
    _, pacing_key = ledger_a._keys(_event(event_id="redis-race-key"))
    assert await redis.inner.zcard(pacing_key) == 1


@pytest.mark.asyncio
async def test_redis_finalize_preserves_original_dedupe_ttl():
    redis = RecordingRedis()
    ledger = RedisPacingLedger(redis)
    event = _event(event_id="ttl-preserve")
    decision = await ledger.reserve(
        event=event, now=BASE, dedupe_window=timedelta(minutes=15),
        observation_window=timedelta(hours=1), weekly_quota=1,
        job_id="continuous-training:ttl")
    assert decision.granted and decision.token
    dedupe_key, _ = ledger._keys(event)
    await redis.inner.pexpire(dedupe_key, 2000)
    before = await redis.inner.pttl(dedupe_key)
    await ledger.finalize(
        token=decision.token,
        report=ContinuousTrainingReport(
            status="completed", event=event, job=None, stages=()),
        now=BASE, dedupe_window=timedelta(minutes=15))
    after = await redis.inner.pttl(dedupe_key)
    assert 0 < before < 3000
    assert 0 < after < 3000
    assert after <= before + 10


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["get", "eval"])
async def test_redis_failure_is_fail_closed_before_training(failure):
    class BrokenRedis:
        async def get(self, _key):
            if failure == "get":
                raise RuntimeError("redis unavailable: secret details")
            return None

        async def eval(self, *_args):
            raise RuntimeError("redis unavailable: secret details")

    calls: list[str] = []
    service = _service(calls, ledger=RedisPacingLedger(BrokenRedis()), clock=Clock())
    result = await service.run(_event(event_id=f"broken-{failure}"))
    assert result.status == "throttled"
    assert result.error_code == "pacing_authority_unavailable"
    assert calls == []


@pytest.mark.asyncio
async def test_invalid_lookup_result_is_fail_closed_before_adapters():
    class MaliciousLedger:
        async def lookup(self, **_kwargs):
            return []  # not the authority's Mapping|None contract

        async def reserve(self, **_kwargs):
            return PacingDecision(True, token="never-used")

        async def finalize(self, **_kwargs):
            return None

    calls: list[str] = []
    result = await _service(calls, ledger=MaliciousLedger(), clock=Clock()).run(
        _event(event_id="invalid-lookup"))
    assert result.error_code == "pacing_authority_invalid"
    assert calls == []


@pytest.mark.asyncio
async def test_invalid_granted_reservation_without_token_cannot_start_training():
    class MaliciousLedger:
        async def lookup(self, **_kwargs):
            return None

        async def check(self, **_kwargs):
            return PacingDecision(True, token="preflight")

        async def reserve(self, **_kwargs):
            return PacingDecision(True)  # granted without an ownership token

        async def finalize(self, **_kwargs):
            return None

    calls: list[str] = []
    result = await _service(calls, ledger=MaliciousLedger(), clock=Clock()).run(
        _event(event_id="invalid-reservation"))
    assert result.error_code == "pacing_authority_invalid"
    assert "training" not in calls


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["check", "reserve"])
async def test_deduplicated_authority_payload_must_be_mapping(phase):
    class MaliciousLedger:
        async def lookup(self, **_kwargs):
            return None

        async def check(self, **_kwargs):
            if phase == "check":
                return PacingDecision(False, reason="deduplicated", existing=[])
            return PacingDecision(True, token="preflight")

        async def reserve(self, **_kwargs):
            if phase == "reserve":
                return PacingDecision(False, reason="deduplicated", existing=[])
            return PacingDecision(True, token="lease")

        async def finalize(self, **_kwargs):
            return None

    calls: list[str] = []
    result = await _service(calls, ledger=MaliciousLedger(), clock=Clock()).run(
        _event(event_id=f"invalid-dedupe-{phase}"))
    assert result.error_code == "pacing_authority_invalid"
    assert "training" not in calls


@pytest.mark.asyncio
async def test_unknown_authority_reason_is_not_returned_to_callers():
    class MaliciousLedger:
        async def lookup(self, **_kwargs):
            return None

        async def check(self, **_kwargs):
            return PacingDecision(False, reason="redis-secret-connection-details")

        async def reserve(self, **_kwargs):
            return PacingDecision(True, token="never-used")

        async def finalize(self, **_kwargs):
            return None

    calls: list[str] = []
    result = await _service(calls, ledger=MaliciousLedger(), clock=Clock()).run(
        _event(event_id="invalid-reason"))
    assert result.error_code == "pacing_authority_invalid"
    assert "redis-secret" not in str(result.as_dict())
    assert "training" not in calls
