"""Compatibility re-export - implementation moved to agent.domain.model_registry_models."""
from agent.domain.model_registry_models import *  # noqa: F401, F403
from agent.domain.model_registry_models import (  # noqa: F401
    _nonempty,
    _FORBIDDEN_PROVIDER_CONFIG_KEYS,
    _assert_provider_config_safe,
    _provider_config_insert_guard,
    _provider_config_update_guard,
    _route_policy_is_append_only,
    _route_policy_cannot_be_deleted,
    _deployment_must_start_registered,
    _deployment_status_transition_guard,
)
