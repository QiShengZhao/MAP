"""Compatibility re-export — implementation moved to agent.scheduling.lock."""
from agent.scheduling.lock import *  # noqa: F401, F403
from agent.scheduling.lock import (  # noqa: F401
    RELEASE_LUA,
    EXTEND_LUA,
)
