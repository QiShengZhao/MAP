"""Compatibility re-export - implementation moved to agent.api.routes_skill."""
from agent.api.routes_skill import *  # noqa: F401, F403
from agent.api.routes_skill import (  # noqa: F401
    _import_url,
    _load_import,
)
