"""3G2 restart-safe automation ledger authority tests."""

import asyncio
from datetime import datetime, timezone

import fakeredis.aioredis
import pytest

from agent.intelligence.continuous.automation import (
    AutomationError,
    AutomationLedgerInvalid,
    AutomationLedgerUnavailable,
    AutomationReservation,
    AutomationTrigger,
    CandidateBatch,
    CandidateProposal,
    ContinuousAutomation,
    GateDecision,
    InMemoryAutomationLedger,
    PaceBudgetDecision,
    RedisAutomationLedger,
)


NOW = datetime(2026, 8, 24, 12, tzinfo=timezone.utc)


def _trigger(event_id: str) -> AutomationTrigger:
    return AutomationTrigger(
        event_id=event_id, tenant_id="tenant-a", env="sim",
        source="source-secret", version="v1", trigger="drift_alert",
        occurred_at=NOW, metadata={"api_token": "metadata-secret"},
    )


class Ports:
    def __init__(self, count=1):
        self.candidates = 0
        self.experiments = 0
        self.count = count

    async def candidate(self, request):
        self.candidates += 1
        await asyncio.sleep(0)
        trigger = request.trigger
        return CandidateBatch(
            "job-1", tuple(CandidateProposal(f"candidate-{i}") for i in range(self.count)),
            (trigger.tenant_id, trigger.env, trigger.source, trigger.version),
        )

    def gate(self, request):
        return GateDecision(True, False, True)

    def pacing(self, request):
        return PaceBudgetDecision(True)

    def experiment(self, request):
        self.experiments += 1
        return {"experiment_id": "experiment-1", "tenant_id": "tenant-a",
                "env": "sim", "mode": "shadow"}


def _service(ports, ledger):
    return ContinuousAutomation(
        candidate_factory=ports.candidate, gate=ports.gate,
        pacing_budget=ports.pacing, experiment_service=ports.experiment,
        candidate_enabled=True, experiment_enabled=True, clock=lambda: NOW,
        automation_ledger=ledger,
    )


@pytest.mark.asyncio
async def test_shared_redis_authority_allows_one_candidate_and_experiment():
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    first_ports, second_ports = Ports(), Ports()
    first = _service(first_ports, RedisAutomationLedger(redis))
    second = _service(second_ports, RedisAutomationLedger(redis))
    results = await asyncio.gather(
        first.handle(_trigger("event-a")), second.handle(_trigger("event-b")))
    assert sum(item.status == "experiment_created" for item in results) == 1
    assert sum(item.status == "duplicate" for item in results) == 1
    assert first_ports.candidates + second_ports.candidates == 1
    assert first_ports.experiments + second_ports.experiments == 1


@pytest.mark.asyncio
async def test_redis_keys_and_values_exclude_raw_scope_metadata_and_secrets():
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    ports = Ports()
    service = _service(ports, RedisAutomationLedger(redis))
    result = await service.handle(_trigger("event-secret"))
    assert result.status == "experiment_created"
    for key in await redis.keys("*"):
        assert "source-secret" not in key
        value = await redis.get(key) if await redis.type(key) == "string" else repr(await redis.hgetall(key))
        assert "source-secret" not in value
        assert "metadata-secret" not in value


@pytest.mark.asyncio
async def test_unknown_or_invalid_ledger_decision_fails_closed_before_candidate():
    class MaliciousLedger:
        async def lookup(self, **kwargs):
            return None

        async def reserve(self, **kwargs):
            return AutomationReservation(False, reason="redis-secret-details")

        async def finalize(self, **kwargs):
            return None

    ports = Ports()
    result = await _service(ports, MaliciousLedger()).handle(_trigger("invalid"))
    assert result.status == "failed"
    assert result.reason == "automation_authority_invalid"
    assert ports.candidates == 0


@pytest.mark.asyncio
async def test_finalize_does_not_revive_expired_reservation():
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    ledger = RedisAutomationLedger(redis)
    decision = await ledger.reserve(
        trigger=_trigger("ttl"), now=NOW, dedupe_window_seconds=1,
        max_candidates_per_week=10, max_triggers_per_week=10,
        weekly_budget=10, estimated_cost=1)
    assert decision.granted and decision.token
    key = ledger._keys(_trigger("ttl"), NOW)[0]
    await redis.delete(key)
    await ledger.finalize(
        token=decision.token, result=type("R", (), {
            "status": "candidate_created", "task_id": "ttl",
            "candidate_ids": (), "experiment_id": None,
            "reason": "", "lineage": {},
        })(), now=NOW, dedupe_window_seconds=1, candidate_count=1)
    assert await redis.get(key) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("ledger_factory", [InMemoryAutomationLedger, RedisAutomationLedger])
async def test_budget_scope_is_shared_across_trigger_kinds(ledger_factory):
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True) if ledger_factory is RedisAutomationLedger else None
    ledger = ledger_factory(redis) if redis is not None else ledger_factory()
    ports = Ports()
    service = ContinuousAutomation(
        candidate_factory=ports.candidate, gate=ports.gate,
        pacing_budget=ports.pacing, experiment_service=ports.experiment,
        candidate_enabled=True, clock=lambda: NOW, automation_ledger=ledger,
        max_candidates_per_week=2, max_candidates_per_trigger=1,
        max_triggers_per_week=2,
    )
    first = await service.handle(_trigger("one"))
    second_trigger = AutomationTrigger(
        event_id="two", tenant_id="tenant-a", env="sim", source="source-secret",
        version="v1", trigger="failure_cluster", occurred_at=NOW,
    )
    second = await service.handle(second_trigger)
    third_trigger = AutomationTrigger(
        event_id="three", tenant_id="tenant-a", env="sim", source="source-secret",
        version="v1", trigger="divergence_report", occurred_at=NOW,
    )
    third = await service.handle(third_trigger)
    assert first.status == second.status == "candidate_created"
    assert third.status == "budget_denied"
    assert ports.candidates == 2


@pytest.mark.asyncio
async def test_concurrent_different_triggers_reserve_candidate_capacity_atomically():
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    ports = Ports()
    ledger_a = RedisAutomationLedger(redis)
    ledger_b = RedisAutomationLedger(redis)
    kwargs = dict(
        gate=ports.gate, pacing_budget=ports.pacing,
        experiment_service=ports.experiment, candidate_enabled=True,
        clock=lambda: NOW, max_candidates_per_week=1,
        max_candidates_per_trigger=1,
    )
    first = ContinuousAutomation(candidate_factory=ports.candidate,
                                 automation_ledger=ledger_a, **kwargs)
    second = ContinuousAutomation(candidate_factory=ports.candidate,
                                  automation_ledger=ledger_b, **kwargs)
    one = _trigger("concurrent-one")
    two = AutomationTrigger(
        event_id="concurrent-two", tenant_id="tenant-a", env="sim",
        source="source-secret", version="v1", trigger="failure_cluster",
        occurred_at=NOW,
    )
    results = await asyncio.gather(first.handle(one), second.handle(two))
    assert sum(item.status == "candidate_created" for item in results) == 1
    assert sum(item.status == "budget_denied" for item in results) == 1
    assert ports.candidates == 1


@pytest.mark.asyncio
async def test_factory_batch_over_reservation_is_failed_and_counted_conservatively():
    ledger = RedisAutomationLedger(fakeredis.aioredis.FakeRedis(decode_responses=True))
    ports = Ports(count=2)
    service = ContinuousAutomation(
        candidate_factory=ports.candidate, gate=ports.gate,
        pacing_budget=ports.pacing, experiment_service=ports.experiment,
        candidate_enabled=True, clock=lambda: NOW, automation_ledger=ledger,
        max_candidates_per_week=2, max_candidates_per_trigger=1,
    )
    result = await service.handle(_trigger("too-many"))
    assert result.status == "failed" and result.reason == "candidate_adapter_error"
    usage = await ledger.usage(trigger=_trigger("other"), now=NOW)
    assert usage["candidates"] == 2


@pytest.mark.asyncio
async def test_prebuilt_candidate_batch_with_wrong_scope_is_failed_and_billed_conservatively():
    class WrongScopePorts(Ports):
        async def candidate(self, request):
            self.candidates += 1
            return CandidateBatch("job-1", (CandidateProposal("candidate-1"),),
                                  ("tenant-other", "sim", "source-secret", "v1"))

    ports = WrongScopePorts()
    ledger = RedisAutomationLedger(fakeredis.aioredis.FakeRedis(decode_responses=True))
    service = ContinuousAutomation(
        candidate_factory=ports.candidate, gate=ports.gate,
        pacing_budget=ports.pacing, experiment_service=ports.experiment,
        candidate_enabled=True, clock=lambda: NOW, automation_ledger=ledger,
        max_candidates_per_week=1, max_candidates_per_trigger=1)
    result = await service.handle(_trigger("wrong-prebuilt-scope"))
    assert result.status == "failed" and result.reason == "candidate_adapter_error"
    assert (await ledger.usage(trigger=_trigger("wrong-prebuilt-scope"), now=NOW))["candidates"] == 1


@pytest.mark.asyncio
async def test_late_finalize_commits_usage_without_reviving_dedupe_snapshot():
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    ledger = RedisAutomationLedger(redis)
    trigger = _trigger("late")
    decision = await ledger.reserve(
        trigger=trigger, now=NOW, dedupe_window_seconds=1,
        max_candidates_per_week=10, max_candidates_per_trigger=1,
        max_triggers_per_week=10, weekly_budget=10, estimated_cost=1)
    result = type("R", (), {
        "status": "candidate_created", "task_id": "late",
        "candidate_ids": ("candidate-1",), "experiment_id": None,
        "reason": "", "lineage": {},
    })()
    # Simulate the short dedupe TTL expiring while the independent lease is
    # still live; finalize must commit usage but cannot recreate this key.
    await redis.delete(ledger._keys(trigger, NOW)[0])
    await ledger.finalize(token=decision.token, result=result,
                          now=NOW.replace(hour=13),
                          dedupe_window_seconds=1, candidate_count=1)
    assert await ledger.lookup(trigger=trigger, now=NOW,
                               dedupe_window_seconds=1) is None
    assert (await ledger.usage(trigger=trigger, now=NOW))["candidates"] == 1


@pytest.mark.asyncio
async def test_in_memory_late_finalize_commits_after_dedupe_expiry():
    ledger = InMemoryAutomationLedger()
    trigger = _trigger("late-memory")
    decision = await ledger.reserve(
        trigger=trigger, now=NOW, dedupe_window_seconds=1,
        max_candidates_per_week=10, max_candidates_per_trigger=1,
        max_triggers_per_week=10, weekly_budget=10, estimated_cost=1)
    result = type("R", (), {
        "status": "candidate_created", "task_id": "late-memory",
        "candidate_ids": ("candidate-1",), "experiment_id": None,
        "reason": "", "lineage": {},
    })()
    await ledger.finalize(token=decision.token, result=result,
                          now=NOW.replace(hour=13),
                          dedupe_window_seconds=1, candidate_count=1)
    assert await ledger.lookup(trigger=trigger, now=NOW.replace(hour=13),
                               dedupe_window_seconds=1) is None
    assert (await ledger.usage(trigger=trigger, now=NOW))["triggers"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("usage", [
    {"candidates": True, "triggers": 0, "spend": 0},
    {"candidates": 1.0, "triggers": 0, "spend": 0},
    {"candidates": 0, "triggers": True, "spend": 0},
    {"candidates": 0, "triggers": 0, "spend": float("nan")},
    {"candidates": 0, "triggers": 0, "spend": float("inf")},
])
async def test_invalid_usage_fails_closed_before_candidate(usage):
    class MaliciousLedger:
        async def lookup(self, **kwargs):
            return None

        async def usage(self, **kwargs):
            return usage

        async def reserve(self, **kwargs):
            raise AssertionError("reserve must not run")

        async def finalize(self, **kwargs):
            return None

    ports = Ports()
    result = await _service(ports, MaliciousLedger()).handle(_trigger("bad-usage"))
    assert result.status == "failed"
    assert result.reason == "automation_authority_invalid"
    assert ports.candidates == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("ledger_factory", [InMemoryAutomationLedger, RedisAutomationLedger])
async def test_zero_dedupe_window_remains_single_flight_then_leaves_no_snapshot(ledger_factory):
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True) if ledger_factory is RedisAutomationLedger else None
    ledger_a = ledger_factory(redis) if redis is not None else ledger_factory()
    # Separate instances are essential for the Redis path: a process-local
    # task cache must not be the thing providing mutual exclusion.
    ledger_b = RedisAutomationLedger(redis) if redis is not None else ledger_a
    first_ports, second_ports = Ports(), Ports()
    kwargs = dict(gate=first_ports.gate, pacing_budget=first_ports.pacing,
                  experiment_service=first_ports.experiment, candidate_enabled=True,
                  dedupe_window_seconds=0, clock=lambda: NOW,
                  max_candidates_per_week=10, max_candidates_per_trigger=1)
    first = ContinuousAutomation(candidate_factory=first_ports.candidate,
                                 automation_ledger=ledger_a, **kwargs)
    second = ContinuousAutomation(candidate_factory=second_ports.candidate,
                                  gate=second_ports.gate, pacing_budget=second_ports.pacing,
                                  experiment_service=second_ports.experiment, candidate_enabled=True,
                                  dedupe_window_seconds=0, clock=lambda: NOW,
                                  max_candidates_per_week=10, max_candidates_per_trigger=1,
                                  automation_ledger=ledger_b)
    results = await asyncio.gather(first.handle(_trigger("zero-window")),
                                   second.handle(_trigger("zero-window")))
    assert sum(item.status == "candidate_created" for item in results) == 1
    assert sum(item.status == "duplicate" for item in results) == 1
    assert first_ports.candidates + second_ports.candidates == 1
    assert await ledger_a.lookup(trigger=_trigger("zero-window"), now=NOW,
                                 dedupe_window_seconds=0) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("candidate_count", [True, -1])
@pytest.mark.parametrize("ledger_factory", [InMemoryAutomationLedger, RedisAutomationLedger])
async def test_invalid_finalize_count_keeps_capacity_pending(ledger_factory, candidate_count):
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True) if ledger_factory is RedisAutomationLedger else None
    ledger = ledger_factory(redis) if redis is not None else ledger_factory()
    trigger = _trigger("invalid-finalize")
    reservation = await ledger.reserve(
        trigger=trigger, now=NOW, dedupe_window_seconds=1,
        max_candidates_per_week=1, max_candidates_per_trigger=1,
        max_triggers_per_week=10, weekly_budget=10, estimated_cost=1)
    assert reservation.granted and reservation.token
    result = type("R", (), {"status": "candidate_created", "task_id": "x",
                             "candidate_ids": (), "experiment_id": None,
                             "reason": "", "lineage": {}})()
    with pytest.raises(AutomationLedgerInvalid):
        await ledger.finalize(token=reservation.token, result=result, now=NOW,
                              dedupe_window_seconds=1, candidate_count=candidate_count)
    denied = await ledger.reserve(
        trigger=AutomationTrigger(event_id="other", tenant_id="tenant-a", env="sim",
                                  source="source-secret", version="v1", trigger="failure_cluster",
                                  occurred_at=NOW),
        now=NOW, dedupe_window_seconds=1, max_candidates_per_week=1,
        max_candidates_per_trigger=1, max_triggers_per_week=10,
        weekly_budget=10, estimated_cost=1)
    assert not denied.granted and denied.reason == "weekly_candidate_limit"


@pytest.mark.asyncio
async def test_redis_malformed_pending_record_fails_closed_without_factory_call():
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    ledger = RedisAutomationLedger(redis)
    trigger = _trigger("malformed-pending")
    _, _, reservations, pending = ledger._keys(trigger, NOW)
    await redis.hset(reservations, "bad-token", "not-a-reservation")
    await redis.zadd(pending, {"bad-token": int(NOW.timestamp() * 1000) + 60_000})
    with pytest.raises(AutomationLedgerUnavailable):
        await ledger.reserve(trigger=trigger, now=NOW, dedupe_window_seconds=1,
                             max_candidates_per_week=10, max_candidates_per_trigger=1,
                             max_triggers_per_week=10, weekly_budget=10, estimated_cost=1)


@pytest.mark.asyncio
async def test_redis_finalize_failure_keeps_pending_when_marker_is_malformed():
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    ledger = RedisAutomationLedger(redis)
    trigger = _trigger("persisted-marker")
    reservation = await ledger.reserve(
        trigger=trigger, now=NOW, dedupe_window_seconds=1,
        max_candidates_per_week=1, max_candidates_per_trigger=1,
        max_triggers_per_week=10, weekly_budget=10, estimated_cost=1)
    assert reservation.token
    await redis.persist(ledger._keys(trigger, NOW)[0])
    result = type("R", (), {"status": "candidate_created", "task_id": "x",
                             "candidate_ids": (), "experiment_id": None,
                             "reason": "", "lineage": {}})()
    with pytest.raises(AutomationLedgerInvalid):
        await ledger.finalize(token=reservation.token, result=result, now=NOW,
                              dedupe_window_seconds=1, candidate_count=1)
    denied = await ledger.reserve(
        trigger=AutomationTrigger(event_id="persisted-marker-other", tenant_id="tenant-a", env="sim",
                                  source="source-secret", version="v1", trigger="failure_cluster",
                                  occurred_at=NOW),
        now=NOW, dedupe_window_seconds=1, max_candidates_per_week=1,
        max_candidates_per_trigger=1, max_triggers_per_week=10,
        weekly_budget=10, estimated_cost=1)
    assert not denied.granted and denied.reason == "weekly_candidate_limit"


@pytest.mark.asyncio
@pytest.mark.parametrize("reservation", [
    AutomationReservation(1, token="token", reserved_candidate_count=1),
    AutomationReservation(True, reason="unknown", token="token", reserved_candidate_count=1),
    AutomationReservation(False, reason="unknown"),
    AutomationReservation(False, reason="weekly_candidate_limit", weekly_spend=float("nan")),
])
async def test_malformed_reservation_outputs_fail_closed(reservation):
    class MaliciousLedger:
        async def lookup(self, **kwargs):
            return None

        async def usage(self, **kwargs):
            return {"candidates": 0, "triggers": 0, "spend": 0}

        async def reserve(self, **kwargs):
            return reservation

        async def finalize(self, **kwargs):
            return None

    ports = Ports()
    result = await _service(ports, MaliciousLedger()).handle(_trigger("bad-reservation"))
    assert result.status == "failed"
    assert result.reason == "automation_authority_invalid"
    assert ports.candidates == 0


@pytest.mark.parametrize("kwargs", [
    {"dedupe_window_seconds": True},
    {"dedupe_window_seconds": float("inf")},
    {"max_candidates_per_week": True},
    {"max_triggers_per_week": True},
])
def test_constructor_rejects_boolean_and_nonfinite_limits(kwargs):
    ports = Ports()
    with pytest.raises(AutomationError):
        ContinuousAutomation(candidate_factory=ports.candidate, gate=ports.gate,
                             pacing_budget=ports.pacing, experiment_service=ports.experiment,
                             candidate_enabled=True, **kwargs)


@pytest.mark.asyncio
@pytest.mark.parametrize("ledger_factory", [InMemoryAutomationLedger, RedisAutomationLedger])
@pytest.mark.parametrize("invalid", [
    {"dedupe_window_seconds": True},
    {"max_candidates_per_week": True},
    {"max_triggers_per_week": 1.0},
    {"weekly_budget": float("nan")},
    {"estimated_cost": float("inf")},
    {"max_candidates_per_trigger": -1},
])
async def test_direct_reservation_input_validation_has_inmemory_redis_parity(ledger_factory, invalid):
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True) if ledger_factory is RedisAutomationLedger else None
    ledger = ledger_factory(redis) if redis is not None else ledger_factory()
    kwargs = dict(trigger=_trigger("direct-invalid"), now=NOW, dedupe_window_seconds=1,
                  max_candidates_per_week=10, max_candidates_per_trigger=1,
                  max_triggers_per_week=10, weekly_budget=10, estimated_cost=1)
    kwargs.update(invalid)
    with pytest.raises(AutomationLedgerUnavailable):
        await ledger.reserve(**kwargs)
