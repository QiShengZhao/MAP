"""Compatibility re-export — implementation moved to map_platform.config."""
from map_platform.config import *  # noqa: F401, F403
from map_platform.config import (  # noqa: F401
    Settings, settings, load_nacos_overrides, log,
)
