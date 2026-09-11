"""Compatibility re-export — implementation moved to platform.simple_cache."""
from thor_platform.simple_cache import *  # noqa: F401, F403
from thor_platform.simple_cache import (  # noqa: F401
    get, set, clear, invalidate_prefix, cached,
)
