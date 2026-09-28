"""Alembic migration environment (sync driver; app runtime uses asyncpg)."""
import os
from pathlib import Path
import sys
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

# The active Thor migration tree is Thor-only. Register the repository root
# for the ``thor`` package; archived mixed revisions live outside this tree.
THOR_ROOT = Path(__file__).resolve().parents[1]
REPOSITORY_ROOT = THOR_ROOT.parent
for import_root in (str(REPOSITORY_ROOT),):
    if import_root not in sys.path:
        sys.path.insert(0, import_root)

from thor.core.config import settings
from thor.core.db_base import Base

# Import models module so all tables register on Base.metadata.
from thor.domain import (  # noqa: F401,E402
    agent_control_models, annotation_models, billing_webhook_models,
    connector_models, d5_roles, data_quality_models, dataset_deletion_governance_models,
    dataset_models, dataset_publication_request_models, deletion_ledger_models,
    eval_models, execution_wait_models, experiment_execution_models,
    guard_models, intelligence_models, lineage_models, metric_models,
    model_registry_models, models, optimization_models, preference_models,
    report_models, reward_models, rsi_models, training_models,
    version_models,
)

config = context.config

if config.config_file_name is not None:
    # Alembic may run inside the pytest process.  The logging helper defaults
    # to disabling every logger created before migration setup, which made
    # later PG-sync and governance audit tests silently lose their records.
    # An Alembic CLI process is isolated anyway, so preserving existing
    # loggers is both production-safe and test-order deterministic.
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def get_sync_url() -> str:
    url = os.getenv("DATABASE_URL", settings.DATABASE_URL)
    if url.startswith("postgresql+asyncpg://"):
        url = url.replace("postgresql+asyncpg://", "postgresql+psycopg2://", 1)
        # asyncpg 的 ssl=require 需转为 psycopg2 的 sslmode=require
        url = url.replace("ssl=require", "sslmode=require")
        return url
    if url.startswith("sqlite+aiosqlite://"):
        return url.replace("sqlite+aiosqlite://", "sqlite://", 1)
    return url


def run_migrations_offline() -> None:
    context.configure(
        url=get_sync_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        transaction_per_migration=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    section = config.get_section(config.config_ini_section) or {}
    section["sqlalchemy.url"] = get_sync_url()
    connectable = engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            # Several historical revisions reapply RLS across every
            # tenant-owned table.  A single transaction for the whole chain
            # retains all relation locks until head and exhausts PostgreSQL's
            # default max_locks_per_transaction on an empty database.
            transaction_per_migration=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
