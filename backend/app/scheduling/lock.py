"""Compatibility re-export — implementation moved to agent.scheduling.lock."""
from thor.scheduling.lock import *  # noqa: F401, F403
from thor.scheduling.lock import (  # noqa: F401
    RELEASE_LUA,
    EXTEND_LUA,
)
