"""Alembic environment scoped to one Commerce owner database per process."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import sys

from alembic import context
from sqlalchemy import pool
from sqlalchemy.ext.asyncio import async_engine_from_config

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from MAPstore.scripts.commerce_migrate import resolve_migration_target  # noqa: E402
from MAPstore.scripts.commerce_migration_baselines import (  # noqa: E402
    Base, _owner_tables,
)

config = context.config
target = resolve_migration_target(os.environ)
DOMAIN = target.domain
# The selector registers Commerce metadata only. Owner hardening is invoked
# separately by commerce_release; Order/ERP images contain no Catalog runtime.
TARGET_TABLES = set(_owner_tables()[DOMAIN])


def _include_object(obj, name, type_, reflected, compare_to, **kwargs):
    if type_ == "table":
        table_name = name
    else:
        table_name = kwargs.get("parent_names", {}).get("table_name")
        if table_name is None:
            table_name = getattr(getattr(obj, "table", None), "name", None)
    return table_name in TARGET_TABLES


def run_migrations_offline() -> None:
    context.configure(
        url=target.url,
        target_metadata=Base.metadata,
        include_object=_include_object,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        compare_server_default=True,
        transaction_per_migration=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def _run_sync_migrations(connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=Base.metadata,
        include_object=_include_object,
        compare_type=True,
        compare_server_default=True,
        transaction_per_migration=True,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    section = config.get_section(config.config_ini_section) or {}
    section["sqlalchemy.url"] = target.url
    connectable = async_engine_from_config(
        section, prefix="sqlalchemy.", poolclass=pool.NullPool)
    async with connectable.connect() as connection:
        await connection.run_sync(_run_sync_migrations)
    await connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
