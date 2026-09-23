import json
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from thor.domain.models import (ExecutionDispatchOutbox, ExecutionInvocation,
                                Run, RunStatus, Session)
from thor.execution import worker
from thor.scheduling import queue as queue_mod
from thor.scheduling import scheduler
from thor.scheduling.lock import DistributedLock


@pytest.fixture
async def scheduler_db_factory(db_engine, monkeypatch):
    from thor_platform import db as db_mod

    factory = async_sessionmaker(db_engine, expire_on_commit=False)

    @asynccontextmanager
    async def _factory():
        async with factory() as session:
            yield session

    monkeypatch.setattr(db_mod, "session_factory", _factory)
    return factory


async def test_enqueue_is_idempotent(redis, monkeypatch):
    monkeypatch.setattr(queue_mod, "redis_client", redis)

    first = await queue_mod.RunQueue.enqueue("t1", "r1", "w1")
    second = await queue_mod.RunQueue.enqueue("t1", "r1", "w1")

    assert first is True
    assert second is False
    entries = await redis.xrange(queue_mod.STREAM)
    assert len(entries) == 1
    assert json.loads(entries[0][1]["data"])["run_id"] == "r1"


async def test_enqueue_uses_distinct_generation_markers(redis, monkeypatch):
    monkeypatch.setattr(queue_mod, "redis_client", redis)

    first = await queue_mod.RunQueue.enqueue(
        "t1", "r-generation", dispatch_generation=0)
    resume = await queue_mod.RunQueue.enqueue(
        "t1", "r-generation", resume=True, dispatch_generation=1)
    duplicate_resume = await queue_mod.RunQueue.enqueue(
        "t1", "r-generation", resume=True, dispatch_generation=1)

    assert first is True
    assert resume is True
    assert duplicate_resume is False
    assert queue_mod.RunQueue.dispatch_key(
        "r-generation", 0) != queue_mod.RunQueue.dispatch_key(
            "r-generation", 1)
    entries = await redis.xrange(queue_mod.STREAM)
    payloads = [json.loads(entry[1]["data"]) for entry in entries]
    assert [payload["dispatch_generation"] for payload in payloads] == [0, 1]


async def test_dispatch_marker_distinguishes_kind_generation_and_resume_mode():
    initial_run = queue_mod.RunQueue.dispatch_key(
        "same-id", 0, kind="run", resume=False, manual_resume=False)
    manual_run = queue_mod.RunQueue.dispatch_key(
        "same-id", 0, kind="run", resume=True, manual_resume=True)
    system_run = queue_mod.RunQueue.dispatch_key(
        "same-id", 2, kind="run", resume=True, manual_resume=False)
    initial_workflow = queue_mod.RunQueue.dispatch_key(
        "same-id", 0, kind="workflow", resume=False,
        manual_resume=False)

    assert len({initial_run, manual_run, system_run, initial_workflow}) == 4
    assert all("same-id" in marker for marker in {
        initial_run, manual_run, system_run, initial_workflow})


async def test_manual_workflow_resume_is_explicit_in_queue_payload(
        redis, monkeypatch):
    monkeypatch.setattr(queue_mod, "redis_client", redis)

    assert await queue_mod.RunQueue.enqueue(
        "t1", "r-manual", kind="workflow", resume=True,
        manual_resume=True) is True

    entries = await redis.xrange(queue_mod.STREAM)
    payload = json.loads(entries[0][1]["data"])
    assert payload["manual_resume"] is True
    assert payload["dispatch_generation"] == 0

    assert await queue_mod.RunQueue.enqueue(
        "t1", "r-manual-run", kind="run", resume=True,
        manual_resume=True) is True
    with pytest.raises(ValueError, match="manual resume"):
        await queue_mod.RunQueue.enqueue(
            "t1", "r-invalid-generation", kind="workflow", resume=True,
            manual_resume=True, dispatch_generation=1)


@pytest.mark.parametrize(
    "resume,manual_resume,generation",
    [
        (False, True, 0),
        (False, False, 1),
        (True, False, 0),
        (True, True, 1),
    ],
)
async def test_queue_rejects_invalid_run_dispatch_modes(
        redis, monkeypatch, resume, manual_resume, generation):
    monkeypatch.setattr(queue_mod, "redis_client", redis)

    with pytest.raises(ValueError, match="run dispatch"):
        await queue_mod.RunQueue.enqueue(
            "t1", "invalid-run-dispatch", kind="run", resume=resume,
            manual_resume=manual_resume,
            dispatch_generation=generation)


async def test_complete_atomically_removes_pending_entry_and_marker(
        redis, monkeypatch):
    monkeypatch.setattr(queue_mod, "redis_client", redis)

    assert await queue_mod.RunQueue.enqueue("t1", "r-complete") is True
    await queue_mod.RunQueue.ensure_group()
    response = await redis.xreadgroup(
        queue_mod.GROUP, "worker-test", {queue_mod.STREAM: ">"}, count=1)
    entry_id = response[0][1][0][0]

    assert await queue_mod.RunQueue.complete(
        entry_id, "r-complete", 0, kind="run", resume=False,
        manual_resume=False) is True
    assert await redis.xlen(queue_mod.STREAM) == 0
    assert (await redis.xpending(queue_mod.STREAM, queue_mod.GROUP))["pending"] == 0
    assert not await redis.exists(
        queue_mod.RunQueue.dispatch_key(
            "r-complete", 0, kind="run", resume=False,
            manual_resume=False))


async def test_old_entry_completion_preserves_newer_dispatch_marker(
        redis, monkeypatch):
    monkeypatch.setattr(queue_mod, "redis_client", redis)

    assert await queue_mod.RunQueue.enqueue("t1", "r-rearmed") is True
    await queue_mod.RunQueue.ensure_group()
    response = await redis.xreadgroup(
        queue_mod.GROUP, "worker-old", {queue_mod.STREAM: ">"}, count=1)
    old_entry_id = response[0][1][0][0]
    marker = queue_mod.RunQueue.dispatch_key("r-rearmed", 0)
    await redis.delete(marker)

    assert await queue_mod.RunQueue.enqueue("t1", "r-rearmed") is True
    marker_value = await redis.get(marker)
    assert marker_value not in (None, old_entry_id)

    assert await queue_mod.RunQueue.complete(
        old_entry_id, "r-rearmed", 0) is True
    assert await redis.get(marker) == marker_value
    entries = await redis.xrange(queue_mod.STREAM)
    assert len(entries) == 1
    assert entries[0][0] == marker_value


async def test_resume_enqueue_atomically_defers_while_execution_is_locked(
        redis, monkeypatch):
    monkeypatch.setattr(queue_mod, "redis_client", redis)
    await redis.set("lock:run:r-locked", "owner", ex=30)

    result = await queue_mod.RunQueue.enqueue(
        "t1", "r-locked", kind="workflow", resume=True,
        dispatch_generation=1, defer_if_locked=True)

    assert result is None
    assert await redis.xlen(queue_mod.STREAM) == 0
    assert not await redis.exists(
        queue_mod.RunQueue.dispatch_key("r-locked", 1))


async def test_lock_extend_does_not_refresh_replaced_owner(redis, monkeypatch):
    from thor.scheduling import lock as lock_mod

    monkeypatch.setattr(lock_mod, "redis_client", redis)
    lock = DistributedLock("run-1", ttl=30)
    assert await lock.acquire()
    await redis.set(lock.key, "new-owner", ex=5)

    assert await lock.extend() is False
    assert await redis.ttl(lock.key) <= 5


async def test_recover_unqueued_runs_dispatches_missing_marker(
        db_session, redis, monkeypatch):
    session = Session(
        id="s1", tenant_id="t1", workspace_id="w1", user_id="u1",
        application_id="app1")
    run = Run(id="r-missing", tenant_id="t1", session_id=session.id,
              user_id="u1", application_id="app1",
              status=RunStatus.queued)
    db_session.add_all([session, run])
    await db_session.commit()

    monkeypatch.setattr(queue_mod, "redis_client", redis)
    monkeypatch.setattr(scheduler, "redis_client", redis)

    recovered = await scheduler.recover_unqueued_runs(db_session)

    assert recovered == 1
    marker = queue_mod.RunQueue.dispatch_key(
        "r-missing", 0, kind="run", resume=False, manual_resume=False)
    assert await redis.exists(marker)
    entries = await redis.xrange(queue_mod.STREAM)
    payload = json.loads(entries[0][1]["data"])
    assert payload["workspace_id"] == "w1"
    assert payload["application_id"] == "app1"


async def test_recover_unqueued_runs_skips_live_outbox_intent(
        db_session, redis, monkeypatch):
    session = Session(
        id="outbox-session", tenant_id="t1", workspace_id="w1",
        user_id="u1", application_id="app1")
    run = Run(
        id="outbox-backed-run", tenant_id="t1", session_id=session.id,
        user_id="u1", application_id="app1", status=RunStatus.queued,
        invocation_id="outbox-invocation")
    invocation = ExecutionInvocation(
        id="outbox-invocation", tenant_id="t1",
        root_invocation_id="outbox-invocation", execution_kind="run",
        execution_id=run.id, application_id="app1", target_kind="agent",
        target_id="agent-1")
    outbox = ExecutionDispatchOutbox(
        tenant_id="t1", invocation_id=invocation.id,
        execution_kind="run", execution_id=run.id,
        application_id="app1", resume=False, dispatch_generation=0,
        status="pending")
    db_session.add_all([session, run, invocation, outbox])
    await db_session.commit()
    monkeypatch.setattr(queue_mod, "redis_client", redis)
    monkeypatch.setattr(scheduler, "redis_client", redis)

    assert await scheduler.recover_unqueued_runs(db_session) == 0
    assert await redis.xlen(queue_mod.STREAM) == 0


@pytest.mark.parametrize("broken_fact", [
    "missing_session", "tenant", "workspace", "application",
])
async def test_recover_unqueued_runs_fails_closed_on_incomplete_identity(
        db_session, redis, monkeypatch, broken_fact):
    session = Session(
        id=f"legacy-session-{broken_fact}",
        tenant_id="other-tenant" if broken_fact == "tenant" else "t1",
        workspace_id="" if broken_fact == "workspace" else "w1",
        user_id="u1",
        application_id=(
            "other-app" if broken_fact == "application" else "app1"))
    run = Run(
        id=f"legacy-run-{broken_fact}", tenant_id="t1",
        session_id=("absent-session" if broken_fact == "missing_session"
                    else session.id),
        user_id="u1", application_id="app1", status=RunStatus.queued)
    db_session.add(run)
    if broken_fact != "missing_session":
        db_session.add(session)
    await db_session.commit()
    monkeypatch.setattr(queue_mod, "redis_client", redis)
    monkeypatch.setattr(scheduler, "redis_client", redis)

    assert await scheduler.recover_unqueued_runs(db_session) == 0
    assert await redis.xlen(queue_mod.STREAM) == 0


async def test_recover_unqueued_runs_filters_outbox_before_limit(
        db_session, redis, monkeypatch):
    session = Session(
        id="legacy-starvation-session", tenant_id="t1", workspace_id="w1",
        user_id="u1", application_id="app1")
    base = datetime.utcnow() - timedelta(days=1)
    rows = [session]
    for index in range(100):
        run = Run(
            id=f"outbox-backed-{index:03d}", tenant_id="t1",
            session_id=session.id, user_id="u1", application_id="app1",
            status=RunStatus.queued,
            created_at=base + timedelta(seconds=index))
        intent = ExecutionDispatchOutbox(
            id=f"outbox-intent-{index:03d}", tenant_id="t1",
            invocation_id=f"outbox-invocation-{index:03d}",
            execution_kind="run", execution_id=run.id,
            application_id="app1", dispatch_generation=0,
            status="pending")
        rows.extend((run, intent))
    legacy = Run(
        id="legacy-after-backed-window", tenant_id="t1",
        session_id=session.id, user_id="u1", application_id="app1",
        status=RunStatus.queued,
        created_at=base + timedelta(seconds=101))
    rows.append(legacy)
    db_session.add_all(rows)
    await db_session.commit()

    monkeypatch.setattr(queue_mod, "redis_client", redis)
    monkeypatch.setattr(scheduler, "redis_client", redis)

    assert await scheduler.recover_unqueued_runs(db_session) == 1
    entries = await redis.xrange(queue_mod.STREAM)
    assert len(entries) == 1
    assert json.loads(entries[0][1]["data"])["run_id"] == legacy.id


async def test_recover_unqueued_runs_terminalizes_historical_dead_intent(
        db_session, redis, monkeypatch):
    session = Session(
        id="dead-recovery-session", tenant_id="t1", workspace_id="w1",
        user_id="u1", application_id="app1")
    run = Run(
        id="dead-recovery-run", tenant_id="t1", session_id=session.id,
        user_id="u1", application_id="app1", status=RunStatus.queued,
        dispatch_generation=0, invocation_id="dead-recovery-invocation")
    intent = ExecutionDispatchOutbox(
        id="dead-recovery-intent", tenant_id="t1",
        invocation_id="dead-recovery-invocation", execution_kind="run",
        execution_id=run.id, application_id="app1",
        dispatch_generation=0, status="dead",
        last_error="queue_unavailable:safe-diagnostic")
    db_session.add_all([session, run, intent])
    await db_session.commit()

    monkeypatch.setattr(queue_mod, "redis_client", redis)
    monkeypatch.setattr(scheduler, "redis_client", redis)

    assert await scheduler.recover_unqueued_runs(db_session) == 0
    await db_session.refresh(run)
    assert run.status == RunStatus.failed
    assert run.finished_at is not None
    assert run.error == "dispatch unavailable:dead-recovery-intent"
    assert await redis.xlen(queue_mod.STREAM) == 0


@pytest.mark.parametrize("initial_status", ["dispatched", "dispatching"])
async def test_requeue_paused_run_supersedes_initial_outbox(
        scheduler_db_factory, redis, monkeypatch, initial_status):
    async with scheduler_db_factory() as db:
        session = Session(
            id="paused-session", tenant_id="t1", workspace_id="w1",
            user_id="u1", application_id="app1")
        run = Run(
            id="paused-run", tenant_id="t1", session_id=session.id,
            user_id="u1", application_id="app1", status=RunStatus.paused,
            dispatch_generation=0, invocation_id="paused-invocation")
        invocation = ExecutionInvocation(
            id="paused-invocation", tenant_id="t1",
            root_invocation_id="paused-invocation", execution_kind="run",
            execution_id=run.id, application_id="app1",
            target_kind="agent", target_id="agent-1")
        outbox = ExecutionDispatchOutbox(
            id="paused-initial-outbox", tenant_id="t1",
            invocation_id=invocation.id, execution_kind="run",
            execution_id=run.id, application_id="app1", resume=False,
            dispatch_generation=0, status=initial_status, attempts=1,
            dispatched_at=datetime.utcnow(),
            locked_at=datetime.utcnow(), lock_token="old-lease",
            last_error="old-error")
        db.add_all([session, run, invocation, outbox])
        await db.commit()

    monkeypatch.setattr(queue_mod, "redis_client", redis)
    initial_marker = queue_mod.RunQueue.dispatch_key(
        "paused-run", 0, kind="run", resume=False,
        manual_resume=False)
    manual_marker = queue_mod.RunQueue.dispatch_key(
        "paused-run", 0, kind="run", resume=True,
        manual_resume=True)
    await redis.set(initial_marker, "stale-initial")
    await redis.delete(initial_marker)

    await scheduler._requeue_paused_run(run)

    assert not await redis.exists(initial_marker)
    assert await redis.exists(manual_marker)
    entries = await redis.xrange(queue_mod.STREAM)
    assert len(entries) == 1
    payload = json.loads(entries[0][1]["data"])
    assert payload["resume"] is True
    assert payload["manual_resume"] is True
    assert payload["dispatch_generation"] == 0

    async with scheduler_db_factory() as db:
        stored = await db.get(Run, "paused-run")
        assert stored.status == RunStatus.queued
        intents = list((await db.scalars(select(
            ExecutionDispatchOutbox).where(
                ExecutionDispatchOutbox.execution_id == "paused-run"
            ))).all())
        assert len(intents) == 1
        intent = intents[0]
        assert intent.id == "paused-initial-outbox"
        assert intent.resume is True
        assert intent.status == "dispatched"
        assert intent.dispatched_at is not None
        assert intent.locked_at is None
        assert intent.lock_token == ""
        assert intent.last_error == ""


async def test_requeue_paused_run_keeps_manual_intent_after_relay_failure(
        scheduler_db_factory, redis, monkeypatch):
    async with scheduler_db_factory() as db:
        session = Session(
            id="retry-session", tenant_id="t1", workspace_id="w1",
            user_id="u1", application_id="app1")
        run = Run(
            id="retry-paused-run", tenant_id="t1", session_id=session.id,
            user_id="u1", application_id="app1", status=RunStatus.paused,
            dispatch_generation=0, invocation_id="retry-invocation")
        invocation = ExecutionInvocation(
            id="retry-invocation", tenant_id="t1",
            root_invocation_id="retry-invocation", execution_kind="run",
            execution_id=run.id, application_id="app1",
            target_kind="agent", target_id="agent-1")
        outbox = ExecutionDispatchOutbox(
            id="retry-initial-outbox", tenant_id="t1",
            invocation_id=invocation.id, execution_kind="run",
            execution_id=run.id, application_id="app1", resume=False,
            dispatch_generation=0, status="dispatched", attempts=1,
            dispatched_at=datetime.utcnow())
        db.add_all([session, run, invocation, outbox])
        await db.commit()

    monkeypatch.setattr(queue_mod, "redis_client", redis)
    initial_marker = queue_mod.RunQueue.dispatch_key(
        run.id, 0, kind="run", resume=False, manual_resume=False)
    manual_marker = queue_mod.RunQueue.dispatch_key(
        run.id, 0, kind="run", resume=True, manual_resume=True)
    async def _redis_unavailable(*args, **kwargs):
        raise ConnectionError("redis unavailable")

    with monkeypatch.context() as relay_failure:
        relay_failure.setattr(
            queue_mod.RunQueue, "enqueue", _redis_unavailable)
        await scheduler._requeue_paused_run(run)

    async with scheduler_db_factory() as db:
        stored = await db.get(Run, run.id)
        intent = await db.get(ExecutionDispatchOutbox, outbox.id)
        assert stored.status == RunStatus.queued
        assert intent.resume is True
        assert intent.status == "pending"
        assert intent.dispatched_at is None
        assert intent.locked_at is None
        assert intent.lock_token == ""
        assert intent.last_error.startswith("queue_unavailable:")
        intent.status = "dispatched"
        intent.dispatched_at = datetime.utcnow()
        await db.commit()

    assert not await redis.exists(initial_marker)
    assert not await redis.exists(manual_marker)
    assert await scheduler.ExecutionDispatchOutboxRelay.rearm_missing_deliveries(
        limit=1) == 1

    assert await scheduler.ExecutionDispatchOutboxRelay.dispatch_due(
        limit=1, execution_id=run.id) == 1
    assert not await redis.exists(initial_marker)
    assert await redis.exists(manual_marker)


async def test_requeue_paused_run_rolls_back_on_contradictory_outbox_identity(
        scheduler_db_factory, redis, monkeypatch):
    from thor.execution.dispatch_outbox import DispatchOutboxError

    async with scheduler_db_factory() as db:
        session = Session(
            id="conflict-session", tenant_id="t1", workspace_id="w1",
            user_id="u1", application_id="app1")
        run = Run(
            id="conflict-paused-run", tenant_id="t1",
            session_id=session.id, user_id="u1", application_id="app1",
            status=RunStatus.paused, dispatch_generation=0,
            invocation_id="conflict-invocation")
        invocation = ExecutionInvocation(
            id="conflict-invocation", tenant_id="t1",
            root_invocation_id="conflict-invocation",
            execution_kind="run", execution_id=run.id,
            application_id="app1", target_kind="agent",
            target_id="agent-1")
        outbox = ExecutionDispatchOutbox(
            id="conflict-initial-outbox", tenant_id="t1",
            invocation_id=invocation.id, execution_kind="run",
            execution_id=run.id, application_id="different-app",
            resume=False, dispatch_generation=0, status="dispatched",
            dispatched_at=datetime.utcnow())
        db.add_all([session, run, invocation, outbox])
        await db.commit()

    monkeypatch.setattr(queue_mod, "redis_client", redis)
    with pytest.raises(DispatchOutboxError):
        await scheduler._requeue_paused_run(run)

    async with scheduler_db_factory() as db:
        stored = await db.get(Run, run.id)
        intent = await db.get(ExecutionDispatchOutbox, outbox.id)
        assert stored.status == RunStatus.paused
        assert intent.resume is False
        assert intent.status == "dispatched"
    assert await redis.xlen(queue_mod.STREAM) == 0


async def test_requeue_paused_legacy_run_creates_manual_outbox(
        scheduler_db_factory, redis, monkeypatch):
    async with scheduler_db_factory() as db:
        session = Session(
            id="legacy-paused-session", tenant_id="t1", workspace_id="w1",
            user_id="u1", application_id="app1")
        run = Run(
            id="legacy-paused-run", tenant_id="t1",
            session_id=session.id, user_id="u1", application_id="app1",
            status=RunStatus.paused, dispatch_generation=0,
            invocation_id="legacy-paused-invocation")
        invocation = ExecutionInvocation(
            id="legacy-paused-invocation", tenant_id="t1",
            root_invocation_id="legacy-paused-invocation",
            execution_kind="run", execution_id=run.id,
            application_id="app1", target_kind="agent",
            target_id="agent-1")
        db.add_all([session, run, invocation])
        await db.commit()

    monkeypatch.setattr(queue_mod, "redis_client", redis)
    await scheduler._requeue_paused_run(run)

    async with scheduler_db_factory() as db:
        stored = await db.get(Run, run.id)
        intent = await db.scalar(select(ExecutionDispatchOutbox).where(
            ExecutionDispatchOutbox.execution_id == run.id))
        assert stored.status == RunStatus.queued
        assert intent is not None
        assert intent.invocation_id == invocation.id
        assert intent.application_id == "app1"
        assert intent.resume is True
        assert intent.dispatch_generation == 0
        assert intent.status == "dispatched"
    assert await redis.exists(queue_mod.RunQueue.dispatch_key(
        run.id, 0, kind="run", resume=True, manual_resume=True))


async def test_requeue_paused_legacy_run_without_invocation_fails_closed(
        scheduler_db_factory, redis, monkeypatch):
    async with scheduler_db_factory() as db:
        session = Session(
            id="incomplete-paused-session", tenant_id="t1",
            workspace_id="w1", user_id="u1", application_id="app1")
        run = Run(
            id="incomplete-paused-run", tenant_id="t1",
            session_id=session.id, user_id="u1", application_id="app1",
            status=RunStatus.paused, dispatch_generation=0)
        db.add_all([session, run])
        await db.commit()

    monkeypatch.setattr(queue_mod, "redis_client", redis)
    with pytest.raises(ValueError, match="invocation"):
        await scheduler._requeue_paused_run(run)

    async with scheduler_db_factory() as db:
        stored = await db.get(Run, run.id)
        assert stored.status == RunStatus.paused
        assert await db.scalar(select(ExecutionDispatchOutbox.id).where(
            ExecutionDispatchOutbox.execution_id == run.id)) is None
    assert await redis.xlen(queue_mod.STREAM) == 0


class _FakeLock:
    async def acquire(self):
        return True

    async def extend(self):
        return True

    async def release(self):
        return None


class _DeniedLock(_FakeLock):
    async def acquire(self):
        return False

    async def extend(self):
        return None


class _CrashingRunner:
    def __init__(self, *args, **kwargs):
        pass

    async def execute(self, **kwargs):
        raise RuntimeError("worker process failure")


class _CompletedRunner:
    def __init__(self, *args, **kwargs):
        pass

    async def execute(self, **kwargs):
        return worker.RunOutcome.COMPLETED


class _WaitingRunner:
    def __init__(self, *args, **kwargs):
        pass

    async def execute(self, **kwargs):
        return worker.RunOutcome.WAITING


@pytest.mark.parametrize("runner_cls,expected_completions", [
    (_CrashingRunner, []),
    (_CompletedRunner, [("1-0", "r1", 3, "run", True, False)]),
    (_WaitingRunner, [("1-0", "r1", 3, "run", True, False)]),
])
async def test_worker_only_acks_handled_runs(
        runner_cls, expected_completions, monkeypatch):
    from thor.execution import dispatch_outbox as outbox_mod

    completions = []

    monkeypatch.setattr(worker, "Runner", runner_cls)
    monkeypatch.setattr(worker, "DistributedLock",
                        lambda *args, **kwargs: _FakeLock())

    async def _current_delivery(**kwargs):
        return True

    monkeypatch.setattr(
        outbox_mod.ExecutionDispatchOutboxService,
        "is_current_run_delivery", _current_delivery)

    async def complete(entry_id, run_id, dispatch_generation=0, *,
                       kind="run", resume=False, manual_resume=False):
        completions.append((
            entry_id, run_id, dispatch_generation, kind, resume,
            manual_resume))

    monkeypatch.setattr(worker.RunQueue, "complete", complete)
    sem = __import__("asyncio").Semaphore(1)

    await worker.handle("1-0", {
        "tenant_id": "t1", "run_id": "r1", "workspace_id": "w1",
        "resume": True, "dispatch_generation": 3,
    }, sem)

    assert completions == expected_completions


async def test_workflow_worker_relays_only_after_releasing_parent_lock(
        monkeypatch):
    from thor.execution import dispatch_outbox as outbox_mod
    from thor.execution import workflow as workflow_mod

    order = []

    class _Workflow:
        def __init__(self, *args, **kwargs):
            pass

        async def execute(self, **kwargs):
            order.append("execute")
            return worker.RunOutcome.WAITING

    class _OrderedLock(_FakeLock):
        async def release(self):
            order.append("release")

    async def _relay(**kwargs):
        order.append("relay")
        return 1

    async def _done(*args, **kwargs):
        return None

    monkeypatch.setattr(workflow_mod, "WorkflowEngine", _Workflow)
    monkeypatch.setattr(worker, "DistributedLock",
                        lambda *args, **kwargs: _OrderedLock())
    monkeypatch.setattr(outbox_mod.ExecutionDispatchOutboxRelay,
                        "dispatch_due", _relay)
    monkeypatch.setattr(worker.RunQueue, "complete", _done)

    await worker.handle("2-0", {
        "tenant_id": "t1", "run_id": "workflow-parent",
        "kind": "workflow", "resume": True, "dispatch_generation": 1,
    }, __import__("asyncio").Semaphore(1))

    assert order == ["execute", "release", "relay"]


async def test_run_worker_relays_only_after_releasing_execution_lock(
        monkeypatch):
    from thor.execution import dispatch_outbox as outbox_mod

    order = []

    class _Runner:
        def __init__(self, *args, **kwargs):
            pass

        async def execute(self, **kwargs):
            order.append("execute")
            return worker.RunOutcome.WAITING

    class _OrderedLock(_FakeLock):
        async def release(self):
            order.append("release")

    async def _relay(**kwargs):
        order.append("relay")
        return 1

    async def _done(*args, **kwargs):
        return None

    async def _current_delivery(**kwargs):
        return True

    monkeypatch.setattr(worker, "Runner", _Runner)
    monkeypatch.setattr(worker, "DistributedLock",
                        lambda *args, **kwargs: _OrderedLock())
    monkeypatch.setattr(outbox_mod.ExecutionDispatchOutboxRelay,
                        "dispatch_due", _relay)
    monkeypatch.setattr(
        outbox_mod.ExecutionDispatchOutboxService,
        "is_current_run_delivery", _current_delivery)
    monkeypatch.setattr(worker.RunQueue, "complete", _done)

    await worker.handle("2-run", {
        "tenant_id": "t1", "run_id": "run-parent",
        "workspace_id": "w1", "application_id": "app1",
        "kind": "run", "resume": True, "dispatch_generation": 1,
    }, __import__("asyncio").Semaphore(1))

    assert order == ["execute", "release", "relay"]


async def test_run_worker_acks_superseded_initial_delivery_without_execution(
        scheduler_db_factory, monkeypatch):
    from thor.execution import dispatch_outbox as outbox_mod

    async with scheduler_db_factory() as db:
        session = Session(
            id="stale-worker-session", tenant_id="t1", workspace_id="w1",
            user_id="u1", application_id="app1")
        run = Run(
            id="stale-worker-run", tenant_id="t1", session_id=session.id,
            user_id="u1", application_id="app1", status=RunStatus.queued,
            dispatch_generation=0, invocation_id="stale-worker-invocation")
        invocation = ExecutionInvocation(
            id="stale-worker-invocation", tenant_id="t1",
            root_invocation_id="stale-worker-invocation",
            execution_kind="run", execution_id=run.id,
            application_id="app1", target_kind="agent",
            target_id="agent-1")
        intent = ExecutionDispatchOutbox(
            id="stale-worker-intent", tenant_id="t1",
            invocation_id=invocation.id, execution_kind="run",
            execution_id=run.id, application_id="app1", resume=True,
            dispatch_generation=0, status="dispatched",
            dispatched_at=datetime.utcnow())
        db.add_all([session, run, invocation, intent])
        await db.commit()

    class _MustNotExecute:
        def __init__(self, *args, **kwargs):
            raise AssertionError("superseded initial delivery executed")

    completions = []

    async def _complete(entry_id, run_id, dispatch_generation=0, **kwargs):
        completions.append((entry_id, run_id, dispatch_generation, kwargs))

    async def _relay(**kwargs):
        return 0

    monkeypatch.setattr(worker, "Runner", _MustNotExecute)
    monkeypatch.setattr(worker, "DistributedLock",
                        lambda *args, **kwargs: _FakeLock())
    monkeypatch.setattr(worker.RunQueue, "complete", _complete)
    monkeypatch.setattr(
        outbox_mod.ExecutionDispatchOutboxRelay, "dispatch_due", _relay)

    await worker.handle("stale-initial-entry", {
        "tenant_id": "t1", "run_id": run.id, "workspace_id": "w1",
        "application_id": "app1", "kind": "run", "resume": False,
        "manual_resume": False, "dispatch_generation": 0,
    }, __import__("asyncio").Semaphore(1))

    assert completions == [(
        "stale-initial-entry", run.id, 0,
        {"kind": "run", "resume": False, "manual_resume": False},
    )]


async def test_run_worker_reclaims_current_delivery_for_running_run(
        scheduler_db_factory, monkeypatch):
    from thor.execution import dispatch_outbox as outbox_mod

    async with scheduler_db_factory() as db:
        session = Session(
            id="reclaim-session", tenant_id="t1", workspace_id="w1",
            user_id="u1", application_id="app1")
        run = Run(
            id="reclaim-run", tenant_id="t1", session_id=session.id,
            user_id="u1", application_id="app1", status=RunStatus.running,
            dispatch_generation=0, invocation_id="reclaim-invocation")
        invocation = ExecutionInvocation(
            id="reclaim-invocation", tenant_id="t1",
            root_invocation_id="reclaim-invocation",
            execution_kind="run", execution_id=run.id,
            application_id="app1", target_kind="agent",
            target_id="agent-1")
        intent = ExecutionDispatchOutbox(
            id="reclaim-intent", tenant_id="t1",
            invocation_id=invocation.id, execution_kind="run",
            execution_id=run.id, application_id="app1", resume=False,
            dispatch_generation=0, status="dispatched",
            dispatched_at=datetime.utcnow())
        db.add_all([session, run, invocation, intent])
        await db.commit()

    executed = []

    class _RecordingRunner:
        def __init__(self, *args, **kwargs):
            pass

        async def execute(self, **kwargs):
            executed.append(kwargs)
            return worker.RunOutcome.COMPLETED

    async def _done(*args, **kwargs):
        return None

    monkeypatch.setattr(worker, "Runner", _RecordingRunner)
    monkeypatch.setattr(worker, "DistributedLock",
                        lambda *args, **kwargs: _FakeLock())
    monkeypatch.setattr(worker.RunQueue, "complete", _done)
    monkeypatch.setattr(
        outbox_mod.ExecutionDispatchOutboxRelay, "dispatch_due", _done)

    await worker.handle("reclaimed-entry", {
        "tenant_id": "t1", "run_id": run.id, "workspace_id": "w1",
        "application_id": "app1", "kind": "run", "resume": False,
        "manual_resume": False, "dispatch_generation": 0,
    }, __import__("asyncio").Semaphore(1))

    assert executed == [{
        "resume": False,
        "manual_resume": False,
        "dispatch_generation": 0,
    }]


async def test_run_worker_acks_old_generation_for_running_run_without_execution(
        scheduler_db_factory, monkeypatch):
    from thor.execution import dispatch_outbox as outbox_mod

    async with scheduler_db_factory() as db:
        session = Session(
            id="old-generation-session", tenant_id="t1", workspace_id="w1",
            user_id="u1", application_id="app1")
        run = Run(
            id="old-generation-run", tenant_id="t1",
            session_id=session.id, user_id="u1", application_id="app1",
            status=RunStatus.running, dispatch_generation=2,
            invocation_id="old-generation-invocation")
        invocation = ExecutionInvocation(
            id="old-generation-invocation", tenant_id="t1",
            root_invocation_id="old-generation-invocation",
            execution_kind="run", execution_id=run.id,
            application_id="app1", target_kind="agent",
            target_id="agent-1")
        old_intent = ExecutionDispatchOutbox(
            id="old-generation-intent", tenant_id="t1",
            invocation_id=invocation.id, execution_kind="run",
            execution_id=run.id, application_id="app1", resume=True,
            dispatch_generation=1, status="dispatched",
            dispatched_at=datetime.utcnow())
        db.add_all([session, run, invocation, old_intent])
        await db.commit()

    class _MustNotExecute:
        def __init__(self, *args, **kwargs):
            raise AssertionError("old generation delivery executed")

    completions = []

    async def _complete(entry_id, run_id, dispatch_generation=0, **kwargs):
        completions.append((entry_id, run_id, dispatch_generation, kwargs))

    async def _relay(**kwargs):
        return 0

    monkeypatch.setattr(worker, "Runner", _MustNotExecute)
    monkeypatch.setattr(worker, "DistributedLock",
                        lambda *args, **kwargs: _FakeLock())
    monkeypatch.setattr(worker.RunQueue, "complete", _complete)
    monkeypatch.setattr(
        outbox_mod.ExecutionDispatchOutboxRelay, "dispatch_due", _relay)

    await worker.handle("old-generation-entry", {
        "tenant_id": "t1", "run_id": run.id, "workspace_id": "w1",
        "application_id": "app1", "kind": "run", "resume": True,
        "manual_resume": False, "dispatch_generation": 1,
    }, __import__("asyncio").Semaphore(1))

    assert completions == [(
        "old-generation-entry", run.id, 1,
        {"kind": "run", "resume": True, "manual_resume": False},
    )]


async def test_workflow_worker_propagates_explicit_manual_resume(monkeypatch):
    from thor.execution import dispatch_outbox as outbox_mod
    from thor.execution import workflow as workflow_mod

    execute_kwargs = []

    class _Workflow:
        def __init__(self, *args, **kwargs):
            pass

        async def execute(self, **kwargs):
            execute_kwargs.append(kwargs)
            return worker.RunOutcome.COMPLETED

    async def _done(*args, **kwargs):
        return None

    monkeypatch.setattr(workflow_mod, "WorkflowEngine", _Workflow)
    monkeypatch.setattr(worker, "DistributedLock",
                        lambda *args, **kwargs: _FakeLock())
    monkeypatch.setattr(outbox_mod.ExecutionDispatchOutboxRelay,
                        "dispatch_due", _done)
    monkeypatch.setattr(worker.RunQueue, "complete", _done)

    await worker.handle("2-1", {
        "tenant_id": "t1", "run_id": "workflow-manual",
        "kind": "workflow", "resume": True, "manual_resume": True,
        "dispatch_generation": 0,
    }, __import__("asyncio").Semaphore(1))

    assert execute_kwargs == [{
        "resume": True, "manual_resume": True, "dispatch_generation": 0,
    }]


@pytest.mark.parametrize(
    "resume,manual_resume,generation",
    [
        (False, False, 0),
        (True, True, 0),
        (True, False, 3),
    ],
)
async def test_run_worker_propagates_complete_dispatch_facts(
        monkeypatch, resume, manual_resume, generation):
    from thor.execution import dispatch_outbox as outbox_mod

    constructed = []
    execute_kwargs = []

    class _Runner:
        def __init__(self, *args, **kwargs):
            constructed.append((args, kwargs))

        async def execute(self, **kwargs):
            execute_kwargs.append(kwargs)
            return worker.RunOutcome.COMPLETED

    async def _current_delivery(**kwargs):
        return True

    async def _done(*args, **kwargs):
        return None

    monkeypatch.setattr(worker, "Runner", _Runner)
    monkeypatch.setattr(worker, "DistributedLock",
                        lambda *args, **kwargs: _FakeLock())
    monkeypatch.setattr(
        outbox_mod.ExecutionDispatchOutboxService,
        "is_current_run_delivery", _current_delivery)
    monkeypatch.setattr(
        outbox_mod.ExecutionDispatchOutboxRelay, "dispatch_due", _done)
    monkeypatch.setattr(worker.RunQueue, "complete", _done)

    await worker.handle("run-dispatch-entry", {
        "tenant_id": "t1",
        "run_id": "run-dispatch",
        "workspace_id": "workspace-1",
        "application_id": "application-1",
        "kind": "run",
        "resume": resume,
        "manual_resume": manual_resume,
        "dispatch_generation": generation,
    }, __import__("asyncio").Semaphore(1))

    assert constructed[0][0][:3] == (
        "t1", "run-dispatch", "workspace-1")
    assert constructed[0][1]["application_id"] == "application-1"
    assert execute_kwargs == [{
        "resume": resume,
        "manual_resume": manual_resume,
        "dispatch_generation": generation,
    }]


async def test_worker_lock_contention_keeps_stream_entries_pending(
        monkeypatch):
    completions = []

    monkeypatch.setattr(worker, "DistributedLock",
                        lambda *args, **kwargs: _DeniedLock())

    async def _complete(entry_id, run_id, dispatch_generation=0, **kwargs):
        completions.append((entry_id, run_id, dispatch_generation, kwargs))

    monkeypatch.setattr(worker.RunQueue, "complete", _complete)

    sem = __import__("asyncio").Semaphore(1)
    await worker.handle("3-0", {
        "tenant_id": "t1", "run_id": "workflow-parent",
        "kind": "workflow", "resume": True, "dispatch_generation": 2,
    }, sem)
    await worker.handle("3-1", {
        "tenant_id": "t1", "run_id": "workflow-initial",
        "kind": "workflow", "resume": False, "dispatch_generation": 0,
    }, sem)
    await worker.handle("3-2", {
        "tenant_id": "t1", "run_id": "run-parent",
        "workspace_id": "workspace-1",
        "application_id": "application-1",
        "kind": "run", "resume": True, "manual_resume": False,
        "dispatch_generation": 2,
    }, sem)

    assert completions == []


@pytest.mark.parametrize("renewal_raises", [False, True])
@pytest.mark.parametrize("suppresses_cancel", [False, True])
async def test_worker_cancels_execution_and_keeps_entry_when_lock_is_lost(
        monkeypatch, renewal_raises, suppresses_cancel):
    asyncio = __import__("asyncio")
    lost = asyncio.Event()
    cancelled = asyncio.Event()
    completions = []

    class _LostLock(_FakeLock):
        async def extend(self):
            lost.set()
            if renewal_raises:
                raise ConnectionError("lease renewal unavailable")
            return False

    class _Runner:
        def __init__(self, *args, **kwargs):
            pass

        async def execute(self, **kwargs):
            try:
                await lost.wait()
                await asyncio.sleep(0)
                return worker.RunOutcome.COMPLETED
            except asyncio.CancelledError:
                cancelled.set()
                if suppresses_cancel:
                    return worker.RunOutcome.COMPLETED
                raise

    real_sleep = asyncio.sleep

    async def _immediate_sleep(_seconds):
        await real_sleep(0)

    async def _current_delivery(**kwargs):
        return True

    async def _complete(*args, **kwargs):
        completions.append((args, kwargs))

    from thor.execution import dispatch_outbox as outbox_mod

    monkeypatch.setattr(worker, "Runner", _Runner)
    monkeypatch.setattr(worker, "DistributedLock",
                        lambda *args, **kwargs: _LostLock())
    monkeypatch.setattr(worker.asyncio, "sleep", _immediate_sleep)
    monkeypatch.setattr(worker.RunQueue, "complete", _complete)
    monkeypatch.setattr(
        outbox_mod.ExecutionDispatchOutboxService,
        "is_current_run_delivery", _current_delivery)

    handle = worker.handle("lost-lock-entry", {
            "tenant_id": "t1", "run_id": "lost-lock-run",
            "workspace_id": "w1", "application_id": "app1",
            "kind": "run", "resume": False,
            "manual_resume": False, "dispatch_generation": 0,
        }, asyncio.Semaphore(1))
    if suppresses_cancel:
        await handle
    else:
        with pytest.raises(asyncio.CancelledError):
            await handle

    assert cancelled.is_set()
    assert completions == []


async def test_worker_completion_requires_final_token_ownership(monkeypatch):
    completions = []

    class _ExpiredLock(_FakeLock):
        async def extend(self):
            return False

    async def _current_delivery(**kwargs):
        return True

    async def _complete(*args, **kwargs):
        completions.append((args, kwargs))

    from thor.execution import dispatch_outbox as outbox_mod

    monkeypatch.setattr(worker, "Runner", _CompletedRunner)
    monkeypatch.setattr(worker, "DistributedLock",
                        lambda *args, **kwargs: _ExpiredLock())
    monkeypatch.setattr(worker.RunQueue, "complete", _complete)
    monkeypatch.setattr(
        outbox_mod.ExecutionDispatchOutboxService,
        "is_current_run_delivery", _current_delivery)

    await worker.handle("expired-before-ack", {
        "tenant_id": "t1", "run_id": "expired-run",
        "workspace_id": "w1", "application_id": "app1",
        "kind": "run", "resume": False,
        "manual_resume": False, "dispatch_generation": 0,
    }, __import__("asyncio").Semaphore(1))

    assert completions == []


async def test_worker_run_commit_guard_rolls_back_after_lease_loss(
        monkeypatch):
    asyncio = __import__("asyncio")
    rolled_back = []
    committed = []

    class _ExpiredLock(_FakeLock):
        async def extend(self):
            return False

    class _Db:
        async def commit(self):
            committed.append(True)

        async def rollback(self):
            rolled_back.append(True)

    class _CommitRunner:
        def __init__(self, *args, discipline=None, **kwargs):
            assert discipline is not None
            self.discipline = discipline

        async def execute(self, **kwargs):
            await self.discipline.commit(_Db())
            return worker.RunOutcome.COMPLETED

    async def _current_delivery(**kwargs):
        return True

    from thor.execution import dispatch_outbox as outbox_mod

    monkeypatch.setattr(worker, "Runner", _CommitRunner)
    monkeypatch.setattr(worker, "DistributedLock",
                        lambda *args, **kwargs: _ExpiredLock())
    monkeypatch.setattr(
        outbox_mod.ExecutionDispatchOutboxService,
        "is_current_run_delivery", _current_delivery)

    with pytest.raises(asyncio.CancelledError):
        await worker.handle("lost-before-commit", {
            "tenant_id": "t1", "run_id": "commit-fenced-run",
            "workspace_id": "w1", "application_id": "app1",
            "kind": "run", "resume": False,
            "manual_resume": False, "dispatch_generation": 0,
        }, asyncio.Semaphore(1))

    assert rolled_back == [True]
    assert committed == []


async def test_worker_periodically_reclaims_pending_stream_entries(
        monkeypatch):
    asyncio = __import__("asyncio")
    handled = asyncio.Event()
    real_sleep = asyncio.sleep

    async def _sleep(_seconds):
        await real_sleep(0)

    async def _claim_stale(consumer):
        assert consumer == "worker-test"
        return [("4-0", {"tenant_id": "t1", "run_id": "r1"})]

    async def _handle(entry_id, task, sem):
        assert entry_id == "4-0"
        assert task["run_id"] == "r1"
        handled.set()

    monkeypatch.setattr(worker.asyncio, "sleep", _sleep)
    monkeypatch.setattr(worker.RunQueue, "claim_stale", _claim_stale)
    monkeypatch.setattr(worker, "handle", _handle)

    task = asyncio.create_task(worker._reclaim_loop(
        "worker-test", asyncio.Semaphore(1)))
    await asyncio.wait_for(handled.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
