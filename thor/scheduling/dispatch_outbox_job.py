"""Bounded scheduler recovery for committed execution dispatch intents."""

import logging

from thor.execution.dispatch_outbox import ExecutionDispatchOutboxRelay
from thor.scheduling import registry


log = logging.getLogger("scheduler.dispatch_outbox")


async def dispatch_execution_outbox() -> None:
    """Drain one bounded batch without aborting the remaining tick jobs."""
    try:
        delivered = await ExecutionDispatchOutboxRelay.dispatch_due(limit=32)
    except Exception:
        log.warning("execution dispatch outbox tick unavailable")
        return
    if delivered:
        log.info("dispatched %d durable execution intents", delivered)


registry.register(registry.Job(
    "dispatch_execution_outbox", dispatch_execution_outbox, kind="tick"))
