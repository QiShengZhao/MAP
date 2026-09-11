"""Compatibility re-export - implementation moved to agent.domain.agent_control_models."""
from agent.domain.agent_control_models import *  # noqa: F401, F403
from agent.domain.agent_control_models import (  # noqa: F401
    _CREDENTIAL_KEYS,
    _nonempty,
    _validate_scope,
    _validate_secret_ref,
    _reject_inline_credentials,
    _ControlPlaneEntity,
    _binding_expiry_and_revocation_guard,
)
