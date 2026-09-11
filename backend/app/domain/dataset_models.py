"""Compatibility re-export - implementation moved to agent.domain.dataset_models."""
from thor.domain.dataset_models import *  # noqa: F401, F403
from thor.domain.dataset_models import (  # noqa: F401
    _reject_frozen_version_mutation,
)
