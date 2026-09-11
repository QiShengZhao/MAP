"""Compatibility re-export - implementation moved to agent.api.routes_skill."""
from thor.api.routes_skill import *  # noqa: F401, F403
from thor.api.routes_skill import (  # noqa: F401
    _import_url,
    _load_import,
)
