"""Bounded scheduler recovery for committed execution dispatch intents."""

import logging

from thor.execution.dispatch_outbox import ExecutionDispatchOutboxRelay
from thor.execution.waits import ExecutionWaitRecovery
from thor.scheduling import registry


log = logging.getLogger("scheduler.dispatch_outbox")


async def dispatch_execution_outbox() -> None:
    """Drain one bounded batch without aborting the remaining tick jobs."""
    try:
        recovered = await ExecutionWaitRecovery.recover_due(limit=32)
    except Exception:
        log.warning("execution wait recovery tick unavailable")
    else:
        if recovered:
            log.info("recovered %d durable execution waits", recovered)
    try:
        rearm = ExecutionDispatchOutboxRelay.rearm_missing_workflow_deliveries
        rearmed = await rearm(limit=32)
    except Exception:
        log.warning("execution delivery recovery tick unavailable")
    else:
        if rearmed:
            log.info("rearmed %d missing workflow deliveries", rearmed)
    try:
        delivered = await ExecutionDispatchOutboxRelay.dispatch_due(limit=32)
    except Exception:
        log.warning("execution dispatch outbox tick unavailable")
        return
    if delivered:
        log.info("dispatched %d durable execution intents", delivered)


registry.register(registry.Job(
    "dispatch_execution_outbox", dispatch_execution_outbox, kind="tick"))
