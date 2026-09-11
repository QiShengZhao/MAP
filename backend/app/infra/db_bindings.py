"""Compatibility re-export — implementation moved to thor_platform.db_bindings."""
from thor_platform.db_bindings import *  # noqa: F401, F403
from thor_platform.db_bindings import (  # noqa: F401
    PLATFORM, AGENT_CONTROL, CATALOG, ORDER, SUPPORT, ERP,
    LOGICAL_DBS, TABLE_DB, db_of, tables_of,
)
