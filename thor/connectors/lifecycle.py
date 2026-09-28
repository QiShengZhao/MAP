"""Agent lifecycle consumption of registered owner observations and outcomes."""
from __future__ import annotations

import asyncio
import logging
import os

from thor.core.config import settings
from .bridge import ConnectorUnavailable, get_signal_bridge

log = logging.getLogger("thor.registered_connectors")


async def consume_registered_signals_once(bridge=None) -> int:
    bridge = bridge or get_signal_bridge()
    scopes = await bridge.registered_scopes(env=settings.THOR_AGENT_ENV)
    consumed = 0
    for scope in scopes:
        try:
            consumed += await bridge.poll(**scope.model_dump())
        except ConnectorUnavailable:
            log.warning("registered signal source unavailable application=%s env=%s",
                        scope.application_id, scope.env)
    return consumed


async def registered_signal_loop() -> None:
    while True:
        try:
            await consume_registered_signals_once()
        except Exception:
            log.warning("registered signal consumption tick unavailable")
        await asyncio.sleep(5)


def start_registered_workers() -> list[asyncio.Task]:
    tasks = []
    if os.getenv("THOR_SIGNAL_CONNECTORS_ENABLED", "false").lower() == "true":
        tasks.append(asyncio.create_task(registered_signal_loop(), name="registered_signal_connectors"))
    if settings.OUTCOME_SETTLER_ENABLED:
        from thor.intelligence.outcome.settler import outcome_settler_loop
        tasks.append(asyncio.create_task(outcome_settler_loop(), name="registered_outcome_settler"))
    return tasks
