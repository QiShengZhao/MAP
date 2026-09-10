"""Compatibility re-export — implementation moved to agent.data.analytics.data_api."""
from agent.data.analytics.data_api import *  # noqa: F401, F403
from agent.data.analytics.data_api import _SQL_IDENTIFIER, _split_sql_list, _compile_registered_query, _metric_definition_from_rows, _SYNC_LOOP_READY, _SYNC_LOOP_LOCK, _sync_loop_worker, _run_coro_sync, _CacheEntry, _RateWindow, _register_builtin_metrics  # noqa: F401
