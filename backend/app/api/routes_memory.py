"""Compatibility re-export - implementation moved to agent.api.routes_memory."""
from agent.api.routes_memory import *  # noqa: F401, F403
from agent.api.routes_memory import (  # noqa: F401
    _out,
    _validate_memory_references,
    _validate_scope_reference,
)
