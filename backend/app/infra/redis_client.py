"""Compatibility re-export — implementation moved to platform.redis_client."""
from thor_platform.redis_client import *  # noqa: F401, F403
from thor_platform.redis_client import redis_client, get_redis  # noqa: F401
