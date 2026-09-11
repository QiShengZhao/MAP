"""Compatibility re-export — implementation moved to agent.scheduling.registry."""
from thor.scheduling.registry import *  # noqa: F401, F403
from thor.scheduling.registry import (  # noqa: F401
    JobFn,
    _KINDS,
    _reset_for_tests,
)
