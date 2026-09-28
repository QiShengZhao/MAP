"""Async Alembic environment for the standalone Commerce identity database."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import sys
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool
from sqlalchemy.ext.asyncio import async_engine_from_config

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from MAPstore.identity.models import Base  # noqa: E402
from MAPstore.identity.audit import AuditBase  # noqa: E402
from MAPstore.identity import models as _models  # noqa: E402,F401

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)


def _identity_url() -> str:
    value = os.environ.get("COMMERCE_IDENTITY_DATABASE_URL", "").strip()
    if not value:
        raise RuntimeError("COMMERCE_IDENTITY_DATABASE_URL is required")
    if not value.startswith(("postgresql+asyncpg://", "sqlite+aiosqlite://")):
        raise RuntimeError("Commerce identity migration requires asyncpg or aiosqlite")
    return value


def run_migrations_offline() -> None:
    context.configure(
        url=_identity_url(), target_metadata=[Base.metadata, AuditBase.metadata],
        literal_binds=True, dialect_opts={"paramstyle": "named"},
        compare_type=True, transaction_per_migration=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def _run_sync_migrations(connection) -> None:
    context.configure(
        connection=connection, target_metadata=[Base.metadata, AuditBase.metadata],
        compare_type=True, transaction_per_migration=True,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    section = config.get_section(config.config_ini_section) or {}
    section["sqlalchemy.url"] = _identity_url()
    connectable = async_engine_from_config(
        section, prefix="sqlalchemy.", poolclass=pool.NullPool)
    async with connectable.connect() as connection:
        await connection.run_sync(_run_sync_migrations)
    await connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
