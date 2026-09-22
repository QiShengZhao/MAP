import asyncio
import logging
import os
import socket

from thor_platform.config import settings
from thor.domain import version_models as _version_models  # noqa: F401
from thor.execution.runner import RunOutcome, Runner
from thor_platform.observability.tracing import setup_tracing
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
        keepalive = asyncio.create_task(_keepalive(lock))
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
                        context_strategy=context_strategy).execute(
                            resume=bool(task.get("resume")))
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


async def _keepalive(lock):
    while True:
        await asyncio.sleep(60)
        await lock.extend()


async def _reclaim_loop(consumer, sem):
    while True:
        await asyncio.sleep(60)
        for entry_id, task in await RunQueue.claim_stale(consumer):
            asyncio.create_task(handle(entry_id, task, sem))


async def main():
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
