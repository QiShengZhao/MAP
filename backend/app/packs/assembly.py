"""Compatibility re-export — implementation moved to agent.packs.assembly."""
from thor.packs.assembly import *  # noqa: F401, F403
from thor.packs.assembly import (  # noqa: F401
    _platform_handlers,
    build_unified_registry,
    build_production_registry,
    legacy_name_map,
)
