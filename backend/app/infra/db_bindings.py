"""Compatibility re-export — implementation moved to map_platform.db_bindings."""
from map_platform.db_bindings import *  # noqa: F401, F403
from map_platform.db_bindings import (  # noqa: F401
    PLATFORM, AGENT_CONTROL, CATALOG, ORDER, SUPPORT, ERP,
    LOGICAL_DBS, TABLE_DB, db_of, tables_of,
)
