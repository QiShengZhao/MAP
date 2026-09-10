"""Compatibility re-export — implementation moved to agent.packs.platform.tools."""
from agent.packs.platform.tools import *  # noqa: F401, F403
from agent.packs.platform.tools import (  # noqa: F401
    DOMAIN,
    LEGACY_NAME_MAP,
    _SCOPE_ENUM,
    build_tools,
    build_pack,
)
