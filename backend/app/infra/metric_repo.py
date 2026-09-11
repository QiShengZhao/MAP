"""Compatibility re-export - implementation moved to agent.governance.metric_repo."""
from thor.governance.metric_repo import *  # noqa: F401, F403
from thor.governance.metric_repo import (  # noqa: F401
    _TABLE_REF,
    _table_name,
    _version_snapshot,
)
