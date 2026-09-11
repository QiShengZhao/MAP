"""Compatibility re-export - implementation moved to agent.api.routes_rsi."""
from agent.api.routes_rsi import *  # noqa: F401, F403
from agent.api.routes_rsi import (  # noqa: F401
    _effective_tenant,
    _route_policy_public,
)
