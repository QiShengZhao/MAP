"""Compatibility re-export — implementation moved to agent.scheduling.job_modules.

This module is a side-effect import aggregator. Importing it triggers job
registration in agent.scheduling.job_modules, which in turn imports the
migrated modules from agent.data.eventbus and agent.data.analytics.
"""
from agent.scheduling.job_modules import *  # noqa: F401, F403
