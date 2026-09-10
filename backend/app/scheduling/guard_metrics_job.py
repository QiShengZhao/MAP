"""Compatibility re-export — implementation moved to agent.scheduling.guard_metrics_job."""
from agent.scheduling.guard_metrics_job import *  # noqa: F401, F403
from agent.scheduling.guard_metrics_job import (  # noqa: F401
    _MISSING_DATA_DEDUP_TTL_SEC,
    _reset_for_tests,
    _build_metric_source,
    _target_from_row,
    _alert_missing_data,
    _alert_deserialize_error,
    _load_persisted_targets,
    _mark_rolled_back_best_effort,
    _evaluate_one,
)
