import json
from types import SimpleNamespace

import pytest

from thor.domain.models import Run, RunStatus
from thor.execution import worker
from thor.scheduling import queue as queue_mod
from thor.scheduling import scheduler
from thor.scheduling.lock import DistributedLock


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

    with pytest.raises(ValueError, match="manual resume"):
        await queue_mod.RunQueue.enqueue(
            "t1", "r-invalid-kind", kind="run", resume=True,
            manual_resume=True)
    with pytest.raises(ValueError, match="manual resume"):
        await queue_mod.RunQueue.enqueue(
            "t1", "r-invalid-generation", kind="workflow", resume=True,
            manual_resume=True, dispatch_generation=1)


async def test_complete_atomically_removes_pending_entry_and_marker(
        redis, monkeypatch):
    monkeypatch.setattr(queue_mod, "redis_client", redis)

    assert await queue_mod.RunQueue.enqueue("t1", "r-complete") is True
    await queue_mod.RunQueue.ensure_group()
    response = await redis.xreadgroup(
        queue_mod.GROUP, "worker-test", {queue_mod.STREAM: ">"}, count=1)
    entry_id = response[0][1][0][0]

    assert await queue_mod.RunQueue.complete(
        entry_id, "r-complete", 0) is True
    assert await redis.xlen(queue_mod.STREAM) == 0
    assert (await redis.xpending(queue_mod.STREAM, queue_mod.GROUP))["pending"] == 0
    assert not await redis.exists(
        queue_mod.RunQueue.dispatch_key("r-complete", 0))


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
    run = Run(id="r-missing", tenant_id="t1", session_id="s1",
              user_id="u1", status=RunStatus.queued)
    db_session.add(run)
    await db_session.commit()

    monkeypatch.setattr(queue_mod, "redis_client", redis)
    monkeypatch.setattr(scheduler, "redis_client", redis)

    recovered = await scheduler.recover_unqueued_runs(db_session)

    assert recovered == 1
    assert await redis.exists(queue_mod.RunQueue.dispatch_key("r-missing"))


class _FakeLock:
    async def acquire(self):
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
    (_CompletedRunner, [("1-0", "r1", 3)]),
    (_WaitingRunner, [("1-0", "r1", 3)]),
])
async def test_worker_only_acks_handled_runs(
        runner_cls, expected_completions, monkeypatch):
    completions = []

    monkeypatch.setattr(worker, "Runner", runner_cls)
    monkeypatch.setattr(worker, "DistributedLock",
                        lambda *args, **kwargs: _FakeLock())

    async def complete(entry_id, run_id, dispatch_generation=0):
        completions.append((entry_id, run_id, dispatch_generation))

    monkeypatch.setattr(worker.RunQueue, "complete", complete)
    sem = __import__("asyncio").Semaphore(1)

    await worker.handle("1-0", {
        "tenant_id": "t1", "run_id": "r1", "workspace_id": "w1",
        "dispatch_generation": 3,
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


async def test_worker_lock_contention_keeps_stream_entries_pending(
        monkeypatch):
    completions = []

    monkeypatch.setattr(worker, "DistributedLock",
                        lambda *args, **kwargs: _DeniedLock())

    async def _complete(entry_id, run_id, dispatch_generation=0):
        completions.append((entry_id, run_id, dispatch_generation))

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

    assert completions == []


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
