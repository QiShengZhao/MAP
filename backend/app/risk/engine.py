"""Compatibility re-export - implementation moved to agent.risk.engine."""
from thor.risk.engine import *  # noqa: F401, F403
from thor.risk.engine import (  # noqa: F401
    _normalize_action,
    _rule_from_row,
)
