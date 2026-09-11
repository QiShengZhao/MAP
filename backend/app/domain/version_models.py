"""Compatibility re-export - implementation moved to agent.domain.version_models."""
from agent.domain.version_models import *  # noqa: F401, F403
from agent.domain.version_models import (  # noqa: F401
    _pre_update_snapshot,
    _next_version,
    _record_version,
    _record_agent_version_lineage_edge,
    _version_before_flush,
)
