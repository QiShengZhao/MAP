import asyncio
import logging
import os
import socket

from thor_platform.config import settings
from thor.governance.environment import validate_agent_environment
from thor.domain import version_models as _version_models  # noqa: F401
from thor.execution.runner import RunOutcome, Runner
from thor_platform.observability.tracing import setup_tracing
from thor.execution.session_discipline import SessionDiscipline
from thor.scheduling.lock import DistributedLock
from thor.scheduling.queue import RunQueue

log = logging.getLogger("worker")
CONCURRENCY = int(os.getenv("WORKER_CONCURRENCY", "4"))


async def handle(entry_id, task, sem):
    async with sem:
        lock = DistributedLock(f"run:{task['run_id']}", ttl=settings.RUN_LOCK_TTL)
        if not await lock.acquire():
            # Keep the delivery in Redis PEL.  It may be the only durable
            # queue copy if the current lock owner dies before completing;
            # the periodic stale claimer retries it after lock release.
            return
        owner_task = asyncio.current_task()
        lease_lost = asyncio.Event()
        keepalive = asyncio.create_task(_keepalive(lock, owner_task, lease_lost))
        handled = False
        try:
            if task.get("kind") == "workflow":
                from thor.execution.workflow import WorkflowEngine
                outcome = await WorkflowEngine(
                    task["tenant_id"], task["run_id"]).execute(
                        resume=bool(task.get("resume")),
                        manual_resume=bool(task.get("manual_resume")),
                        dispatch_generation=int(
                            task.get("dispatch_generation") or 0))
            else:
                from thor.execution.dispatch_outbox import (
                    ExecutionDispatchOutboxService)
                current = await (
                    ExecutionDispatchOutboxService
                    .is_current_run_delivery(
                        tenant_id=task.get("tenant_id", ""),
                        run_id=task.get("run_id", ""),
                        workspace_id=task.get("workspace_id", ""),
                        application_id=task.get("application_id", ""),
                        resume=bool(task.get("resume")),
                        manual_resume=bool(task.get("manual_resume")),
                        dispatch_generation=int(
                            task.get("dispatch_generation") or 0),
                    ))
                if not current:
                    outcome = RunOutcome.STALE
                else:
                    context_strategy = None
                    if settings.SEMANTICA_CONTEXT_ENABLED:
                        from thor.engine.harness.semantica_strategy import (
                            SemanticaContextStrategy)
                        context_strategy = SemanticaContextStrategy(
                            task["tenant_id"])
                    outcome = await Runner(
                        task["tenant_id"], task["run_id"],
                        task.get("workspace_id", ""),
                        application_id=task.get("application_id", ""),
                        context_strategy=context_strategy,
                        discipline=_lease_guarded_discipline(
                            lock, lease_lost)).execute(
                            resume=bool(task.get("resume")),
                            manual_resume=bool(
                                task.get("manual_resume")),
                            dispatch_generation=int(
                                task.get("dispatch_generation") or 0),
                        )
            handled = outcome in {
                RunOutcome.COMPLETED, RunOutcome.FAILED,
                RunOutcome.PAUSED, RunOutcome.CANCELLED,
                RunOutcome.WAITING, RunOutcome.STALE,
            }
            if outcome == RunOutcome.PAUSED:
                log.info("run %s paused (normal exit)", task["run_id"])
        except Exception:
            log.exception("run %s crashed", task["run_id"])
        finally:
            keepalive.cancel()
            try:
                await keepalive
            except asyncio.CancelledError:
                pass
            if not lease_lost.is_set():
                try:
                    still_owner = await lock.extend()
                except Exception:
                    still_owner = False
                if not still_owner:
                    lease_lost.set()
            if lease_lost.is_set():
                handled = False
            await lock.release()
            if handled:
                try:
                    from thor.execution.dispatch_outbox import (
                        ExecutionDispatchOutboxRelay)
                    await ExecutionDispatchOutboxRelay.dispatch_due(limit=32)
                except Exception:
                    log.warning(
                        "execution wake relay unavailable after lock release")
            if handled:
                await RunQueue.complete(
                    entry_id, task["run_id"],
                    int(task.get("dispatch_generation") or 0),
                    kind=task.get("kind") or "run",
                    resume=bool(task.get("resume")),
                    manual_resume=bool(task.get("manual_resume")))


def _lease_guarded_discipline(lock, lease_lost) -> SessionDiscipline:
    """Fence each Run commit with the Redis lock token that owns execution."""

    async def _commit(db) -> None:
        if not lease_lost.is_set():
            try:
                owned = await lock.extend()
            except Exception:
                owned = False
            if owned:
                await db.commit()
                return
            lease_lost.set()
        try:
            await db.rollback()
        finally:
            raise asyncio.CancelledError()

    return SessionDiscipline(commit_fn=_commit)


async def _keepalive(lock, owner_task, lease_lost):
    interval = min(60.0, max(0.01, float(settings.RUN_LOCK_TTL) / 3))
    while True:
        await asyncio.sleep(interval)
        try:
            renewed = await lock.extend()
        except Exception:
            renewed = False
        if not renewed:
            lease_lost.set()
            log.error("execution lock ownership lost; cancelling worker task")
            if owner_task is not None:
                owner_task.cancel()
            return


async def _reclaim_loop(consumer, sem):
    while True:
        await asyncio.sleep(60)
        for entry_id, task in await RunQueue.claim_stale(consumer):
            asyncio.create_task(handle(entry_id, task, sem))


async def main():
    validate_agent_environment(settings.ENV, settings.THOR_AGENT_ENV)
    logging.basicConfig(level=logging.INFO)
    setup_tracing("agent-worker")
    consumer = f"worker-{socket.gethostname()}-{os.getpid()}"
    sem = asyncio.Semaphore(CONCURRENCY)
    log.info("worker %s started", consumer)
    for entry_id, task in await RunQueue.claim_stale(consumer):
        asyncio.create_task(handle(entry_id, task, sem))
    reclaimer = asyncio.create_task(_reclaim_loop(consumer, sem))
    async for entry_id, task in RunQueue.consume(consumer):
        asyncio.create_task(handle(entry_id, task, sem))
    await reclaimer


if __name__ == "__main__":
    asyncio.run(main())
