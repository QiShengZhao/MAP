"""Compatibility re-export — implementation moved to agent.data.lake."""
from agent.data.lake import *  # noqa: F401, F403
from agent.data.lake import (  # noqa: F401
    _NONCURRENT_VERSION_EXPIRATION_DAYS, _lifecycle_rules, _ensured,
    _reset_for_tests, _KNOWN_TOPICS, _is_legacy_event_key,
)
