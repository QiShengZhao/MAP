"""Compatibility re-export - implementation moved to agent.governance.annotation_repo."""
from agent.governance.annotation_repo import *  # noqa: F401, F403
from agent.governance.annotation_repo import (  # noqa: F401
    _validate_target_refs,
    _require_bool,
)
