"""Alembic migration environment (sync driver; app runtime uses asyncpg)."""
import os
from pathlib import Path
import sys
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

# Alembic is invoked from both the repository root and ``backend/`` (CI and
# the production runbook use the latter).  Register both import roots before
# loading models so top-level ``thor``/``thor_platform``/``MAPstore`` packages
# are available without relying on an ambient PYTHONPATH.
BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPOSITORY_ROOT = BACKEND_ROOT.parent
for import_root in (str(REPOSITORY_ROOT), str(BACKEND_ROOT)):
    if import_root not in sys.path:
        sys.path.insert(0, import_root)

from thor_platform.config import settings
from thor_platform.db_base import Base

# Import models module so all tables register on Base.metadata.
import thor.domain.models  # noqa: F401
# Commerce models are owned by MAPstore; importing them here is required for
# the initial create_all revision and for Alembic autogenerate to see their
# tables without relying on route/service import order.
from MAPstore.backend.domain import (  # noqa: F401,E402
    catalog_models,
    commerce_order_models,
    c4_product_model,
    c5_storefront_models,
    c6_ugc_models,
    d3_inventory_integrity,
    d4_openapi_models,
    d6_data_transfer,
    e1_notifications,
    e2_customers,
    e3_b2b,
    e4_apac,
    erp_models,
    fulfillment_saga_models,
    order_event_models,
    order_models,
    support_models,
)
from thor.domain import models as agent_models  # noqa: F401,E402
from thor.domain import dataset_models  # noqa: F401,E402
from thor.domain import model_registry_models  # noqa: F401,E402
from thor.domain import training_models  # noqa: F401,E402
from thor.domain import agent_control_models  # noqa: F401,E402
from thor.domain import deletion_ledger_models  # noqa: F401,E402
from thor.domain import dataset_deletion_governance_models  # noqa: F401,E402
from thor.domain import dataset_publication_request_models  # noqa: F401,E402
from thor.domain import billing_webhook_models  # noqa: F401,E402
from thor.domain import execution_wait_models  # noqa: F401,E402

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
