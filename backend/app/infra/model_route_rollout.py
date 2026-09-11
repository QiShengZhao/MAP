"""Compatibility re-export - implementation moved to agent.governance.model_route_rollout."""
from agent.governance.model_route_rollout import *  # noqa: F401, F403
from agent.governance.model_route_rollout import (  # noqa: F401
    _digest,
    _normalized_weights,
    _applied_candidate,
    _activate_policy,
)
