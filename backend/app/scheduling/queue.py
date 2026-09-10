"""Compatibility re-export — implementation moved to agent.scheduling.queue."""
from agent.scheduling.queue import *  # noqa: F401, F403
from agent.scheduling.queue import (  # noqa: F401
    PENDING_IDLE_MS,
    DISPATCH_TTL_SECONDS,
    ENQUEUE_LUA,
)
