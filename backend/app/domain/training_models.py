"""Compatibility re-export - implementation moved to agent.domain.training_models."""
from agent.domain.training_models import *  # noqa: F401, F403
from agent.domain.training_models import (  # noqa: F401
    _SAFE_TOKEN,
    _RAW_SECRET_TAG,
    _SENSITIVE_REF_KEY,
    _validate_scope,
    _nonempty,
    _validate_secret_ref,
    _validate_uri,
    _TrainingEntity,
    _guard_job_state,
)
