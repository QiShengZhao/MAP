"""PostgreSQL regression coverage for the application-id bridge migration."""

import importlib.util
import os
from pathlib import Path
import uuid

from alembic.migration import MigrationContext
from alembic.operations import Operations
import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url


MIGRATION_PATH = (
    Path(__file__).resolve().parents[3]
    / "integration/legacy/thor_alembic_versions/20260910_0196_application_id_bridge.py"
)
SIMPLE_TABLES = (
    "runs",
    "sessions",
    "memory_items",
    "agent_decisions",
    "decision_outcomes",
    "agent_trajectories",
)


def _migration():
    spec = importlib.util.spec_from_file_location(
        "application_id_bridge_0196", MIGRATION_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _postgres_url():
    raw = os.getenv("T17_MIGRATION_DATABASE_URL")
    if not raw:
        pytest.skip("set T17_MIGRATION_DATABASE_URL to a disposable local PostgreSQL")
    url = make_url(raw)
    if url.host not in {"127.0.0.1", "localhost"} or url.database != "postgres":
        raise ValueError("0196 migration test requires a local PostgreSQL postgres database")
    return url.set(drivername="postgresql+psycopg2")


def test_0196_accepts_current_bootstrap_unique_constraint() -> None:
    """Fresh 0001 uses current metadata, so 0196 must accept its target shape."""
    url = _postgres_url()
    schema = "application_id_0196_" + uuid.uuid4().hex
    admin = create_engine(url)
    engine = create_engine(
        url,
        connect_args={"options": f"-csearch_path={schema},public"},
    )
    try:
        with admin.begin() as conn:
            conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        with engine.begin() as conn:
            conn.exec_driver_sql("""
                CREATE TABLE agent_defs (
                    id VARCHAR(36) PRIMARY KEY,
                    tenant_id VARCHAR(36) NOT NULL,
                    application_id VARCHAR(128) NOT NULL DEFAULT '',
                    name VARCHAR(64) NOT NULL,
                    UNIQUE (tenant_id, application_id, name)
                )
            """)
            conn.exec_driver_sql(
                "CREATE INDEX ix_agent_defs_application_id "
                "ON agent_defs (application_id)")
            for table in SIMPLE_TABLES:
                conn.exec_driver_sql(
                    f'CREATE TABLE "{table}" (id VARCHAR(36) PRIMARY KEY)')

            with Operations.context(MigrationContext.configure(conn)):
                _migration().upgrade()

            constraints = inspect(conn).get_unique_constraints("agent_defs")
            assert {
                tuple(constraint["column_names"]) for constraint in constraints
            } == {("tenant_id", "application_id", "name")}
            for table in SIMPLE_TABLES:
                columns = {column["name"] for column in inspect(conn).get_columns(table)}
                assert "application_id" in columns
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        admin.dispose()


def test_0196_replaces_legacy_unique_constraint_and_round_trips() -> None:
    url = _postgres_url()
    schema = "application_id_0196_legacy_" + uuid.uuid4().hex
    admin = create_engine(url)
    engine = create_engine(
        url,
        connect_args={"options": f"-csearch_path={schema},public"},
    )
    try:
        with admin.begin() as conn:
            conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        with engine.begin() as conn:
            conn.exec_driver_sql("""
                CREATE TABLE agent_defs (
                    id VARCHAR(36) PRIMARY KEY,
                    tenant_id VARCHAR(36) NOT NULL,
                    name VARCHAR(64) NOT NULL,
                    UNIQUE (tenant_id, name)
                )
            """)
            for table in SIMPLE_TABLES:
                conn.exec_driver_sql(
                    f'CREATE TABLE "{table}" (id VARCHAR(36) PRIMARY KEY)')

            with Operations.context(MigrationContext.configure(conn)):
                migration = _migration()
                migration.upgrade()
                upgraded = {
                    tuple(constraint["column_names"])
                    for constraint in inspect(conn).get_unique_constraints("agent_defs")
                }
                assert upgraded == {("tenant_id", "application_id", "name")}
                migration.downgrade()

            downgraded = {
                tuple(constraint["column_names"])
                for constraint in inspect(conn).get_unique_constraints("agent_defs")
            }
            assert downgraded == {("tenant_id", "name")}
            assert "application_id" not in {
                column["name"] for column in inspect(conn).get_columns("agent_defs")
            }
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        admin.dispose()
