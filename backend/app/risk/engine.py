"""Compatibility re-export - implementation moved to agent.risk.engine."""
from agent.risk.engine import *  # noqa: F401, F403
from agent.risk.engine import (  # noqa: F401
    _normalize_action,
    _rule_from_row,
)
