"""Compatibility re-export — implementation moved to thor_platform.config."""
from thor_platform.config import *  # noqa: F401, F403
from thor_platform.config import (  # noqa: F401
    Settings, settings, load_nacos_overrides, log,
)
