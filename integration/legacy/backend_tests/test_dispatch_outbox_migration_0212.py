import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
import pytest
from sqlalchemy import MetaData, String, create_engine, inspect

from thor.domain.models import ExecutionDispatchOutbox


MIGRATION_PATH = (
    Path(__file__).resolve().parents[3]
    / "integration/legacy/thor_alembic_versions/20260921_0212_execution_dispatch_outbox.py"
)


def _migration():
    assert MIGRATION_PATH.is_file(), (
        "M2 execution dispatch migration 0212 must be present in the Alembic chain"
    )
    spec = importlib.util.spec_from_file_location("dispatch_outbox_0212", MIGRATION_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_0212_adds_execution_dispatch_outbox_and_round_trips() -> None:
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            with Operations.context(MigrationContext.configure(conn)):
                migration = _migration()
                migration.upgrade()
                inspector = inspect(conn)
                columns = {
                    column["name"]
                    for column in inspector.get_columns("execution_dispatch_outbox")
                }
                assert {
                    "id", "tenant_id", "invocation_id", "execution_kind",
                    "execution_id", "application_id", "resume", "status",
                    "attempts", "available_at", "locked_at", "lock_token",
                    "dispatched_at", "last_error", "created_at", "updated_at",
                } <= columns
                unique_constraints = inspector.get_unique_constraints(
                    "execution_dispatch_outbox")
                assert any(
                    set(constraint["column_names"]) == {
                        "tenant_id", "execution_kind", "execution_id"
                    }
                    for constraint in unique_constraints
                )
                assert {
                    check["name"] for check in inspector.get_check_constraints(
                        "execution_dispatch_outbox")
                } >= {
                    "ck_execution_dispatch_outbox_kind",
                    "ck_execution_dispatch_outbox_status",
                }
                assert {
                    index["name"]: tuple(index["column_names"])
                    for index in inspector.get_indexes(
                        "execution_dispatch_outbox")
                } == {
                    "ix_execution_dispatch_outbox_due": (
                        "status", "available_at", "created_at"),
                    "ix_execution_dispatch_outbox_tenant": (
                        "tenant_id", "created_at"),
                }
                migration.downgrade()
                assert not inspect(conn).has_table("execution_dispatch_outbox")
    finally:
        engine.dispose()


def test_0212_rejects_preexisting_table_without_delivery_constraints() -> None:
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql("""
                CREATE TABLE execution_dispatch_outbox (
                    id VARCHAR(36) PRIMARY KEY,
                    tenant_id VARCHAR(36) NOT NULL,
                    invocation_id VARCHAR(36) NOT NULL,
                    execution_kind VARCHAR(32) NOT NULL,
                    execution_id VARCHAR(36) NOT NULL,
                    application_id VARCHAR(128) NOT NULL DEFAULT '',
                    resume BOOLEAN NOT NULL DEFAULT 0,
                    status VARCHAR(16) NOT NULL DEFAULT 'pending',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    available_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    locked_at DATETIME,
                    lock_token VARCHAR(36) NOT NULL DEFAULT '',
                    dispatched_at DATETIME,
                    last_error VARCHAR(128) NOT NULL DEFAULT '',
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """)
            with Operations.context(MigrationContext.configure(conn)):
                with pytest.raises(RuntimeError, match="schema contract"):
                    _migration().upgrade()
            assert inspect(conn).has_table("execution_dispatch_outbox")
    finally:
        engine.dispose()


def test_0212_accepts_exact_successor_shape_from_current_create_all() -> None:
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            ExecutionDispatchOutbox.__table__.create(conn)
            with Operations.context(MigrationContext.configure(conn)):
                migration = _migration()
                migration.upgrade()
                with pytest.raises(RuntimeError, match="predates this migration"):
                    migration.downgrade()
            assert inspect(conn).has_table("execution_dispatch_outbox")
    finally:
        engine.dispose()


def test_0212_rejects_malformed_successor_generation_column() -> None:
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            table = ExecutionDispatchOutbox.__table__.to_metadata(MetaData())
            table.c.dispatch_generation.type = String(8)
            table.create(conn)
            with Operations.context(MigrationContext.configure(conn)):
                with pytest.raises(RuntimeError, match="dispatch generation"):
                    _migration().upgrade()
    finally:
        engine.dispose()
