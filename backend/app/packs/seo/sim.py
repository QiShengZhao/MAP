"""Compatibility re-export — implementation moved to agent.packs.seo.sim."""
from agent.packs.seo.sim import *  # noqa: F401, F403
from agent.packs.seo.sim import (  # noqa: F401
    _EPOCH,
    Page,
    _DEFAULT_PARAMS,
    _SCENARIO_BASE,
    SeoSim,
    evaluate_effect,
    build_handlers,
)
