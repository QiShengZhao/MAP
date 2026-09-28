import importlib
import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
import pytest
from sqlalchemy import (CheckConstraint, MetaData, UniqueConstraint,
                        create_engine, inspect)

from thor.domain.execution_wait_models import ExecutionWait
from thor.domain.models import ExecutionDispatchOutbox, WorkflowRun


MIGRATION_PATH = (
    Path(__file__).resolve().parents[3]
    / "integration/legacy/thor_alembic_versions/20260921_0213_execution_waits.py"
)


def _migration():
    assert MIGRATION_PATH.is_file(), (
        "M2 durable-wait migration 0213 must be present in the Alembic chain"
    )
    spec = importlib.util.spec_from_file_location("execution_waits_0213", MIGRATION_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _seed_0212_schema(conn) -> None:
    conn.exec_driver_sql("""
        CREATE TABLE workflow_runs (
            id VARCHAR(36) PRIMARY KEY,
            tenant_id VARCHAR(36) NOT NULL,
            workflow_id VARCHAR(36) NOT NULL,
            status VARCHAR(20) NOT NULL DEFAULT 'queued'
        )
    """)
    migration_path = (
        Path(__file__).resolve().parents[3]
        / "integration/legacy/thor_alembic_versions/20260921_0212_execution_dispatch_outbox.py"
    )
    spec = importlib.util.spec_from_file_location("dispatch_outbox_0212", migration_path)
    assert spec and spec.loader
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    with Operations.context(MigrationContext.configure(conn)):
        migration.upgrade()


def test_execution_wait_model_contract_is_registered() -> None:
    module = importlib.import_module("thor.domain.execution_wait_models")
    model = module.ExecutionWait
    table = model.__table__

    assert table.name == "execution_waits"
    assert {
        "tenant_id", "invocation_id", "parent_execution_kind",
        "parent_execution_id", "parent_node_id", "child_execution_kind",
        "child_execution_id", "status", "resume_generation", "deadline_at",
        "result_status", "result", "error", "settled_at", "consumed_at",
    } <= set(table.c.keys())
    assert {
        constraint.name for constraint in table.constraints
    } >= {
        "uq_execution_waits_invocation",
        "uq_execution_waits_parent_node",
        "ck_execution_waits_parent_kind",
        "ck_execution_waits_child_kind",
        "ck_execution_waits_status",
    }
    assert {index.name for index in table.indexes} == {
        "ix_execution_waits_child",
        "ix_execution_waits_parent_status",
        "ix_execution_waits_recovery",
    }


def test_0213_adds_generation_and_execution_waits_then_round_trips() -> None:
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            _seed_0212_schema(conn)
            with Operations.context(MigrationContext.configure(conn)):
                migration = _migration()
                migration.upgrade()
                inspector = inspect(conn)
                assert "dispatch_generation" in {
                    column["name"]
                    for column in inspector.get_columns("workflow_runs")
                }
                assert "dispatch_generation" in {
                    column["name"]
                    for column in inspector.get_columns(
                        "execution_dispatch_outbox")
                }
                unique = {
                    tuple(constraint["column_names"])
                    for constraint in inspector.get_unique_constraints(
                        "execution_dispatch_outbox")
                }
                assert unique == {(
                    "tenant_id", "execution_kind", "execution_id",
                    "dispatch_generation",
                )}
                assert {
                    check["name"] for check in inspector.get_check_constraints(
                        "execution_dispatch_outbox")
                } >= {
                    "ck_execution_dispatch_outbox_kind",
                    "ck_execution_dispatch_outbox_status",
                }
                assert {
                    index["name"] for index in inspector.get_indexes(
                        "execution_dispatch_outbox")
                } == {
                    "ix_execution_dispatch_outbox_due",
                    "ix_execution_dispatch_outbox_tenant",
                }
                assert inspector.has_table("execution_waits")
                assert {
                    check["name"] for check in inspector.get_check_constraints(
                        "execution_waits")
                } >= {
                    "ck_execution_waits_parent_kind",
                    "ck_execution_waits_child_kind",
                    "ck_execution_waits_status",
                }
                assert {
                    index["name"]: tuple(index["column_names"])
                    for index in inspector.get_indexes("execution_waits")
                } == {
                    "ix_execution_waits_child": (
                        "tenant_id", "child_execution_kind",
                        "child_execution_id"),
                    "ix_execution_waits_parent_status": (
                        "tenant_id", "parent_execution_id", "status"),
                    "ix_execution_waits_recovery": (
                        "status", "deadline_at", "created_at"),
                }

                migration.downgrade()
                inspector = inspect(conn)
                assert not inspector.has_table("execution_waits")
                assert "dispatch_generation" not in {
                    column["name"]
                    for column in inspector.get_columns("workflow_runs")
                }
                assert "dispatch_generation" not in {
                    column["name"]
                    for column in inspector.get_columns(
                        "execution_dispatch_outbox")
                }
                unique = {
                    tuple(constraint["column_names"])
                    for constraint in inspector.get_unique_constraints(
                        "execution_dispatch_outbox")
                }
                assert unique == {(
                    "tenant_id", "execution_kind", "execution_id",
                )}
                assert {
                    index["name"] for index in inspector.get_indexes(
                        "execution_dispatch_outbox")
                } == {
                    "ix_execution_dispatch_outbox_due",
                    "ix_execution_dispatch_outbox_tenant",
                }
    finally:
        engine.dispose()


def test_0213_rejects_preexisting_wait_table_without_checks() -> None:
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            _seed_0212_schema(conn)
            wait_table = ExecutionWait.__table__.to_metadata(MetaData())
            for constraint in list(wait_table.constraints):
                if isinstance(constraint, CheckConstraint):
                    wait_table.constraints.remove(constraint)
            wait_table.create(conn)
            with Operations.context(MigrationContext.configure(conn)):
                with pytest.raises(RuntimeError, match="check constraints"):
                    _migration().upgrade()
    finally:
        engine.dispose()


def test_0213_accepts_exact_current_create_all_successor_shape() -> None:
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            WorkflowRun.__table__.create(conn)
            ExecutionDispatchOutbox.__table__.create(conn)
            ExecutionWait.__table__.create(conn)
            dispatch_path = (
                Path(__file__).resolve().parents[3]
                / "integration/legacy/thor_alembic_versions/"
                "20260921_0212_execution_dispatch_outbox.py"
            )
            dispatch_spec = importlib.util.spec_from_file_location(
                "dispatch_outbox_0212_successor", dispatch_path)
            assert dispatch_spec and dispatch_spec.loader
            dispatch_migration = importlib.util.module_from_spec(dispatch_spec)
            dispatch_spec.loader.exec_module(dispatch_migration)
            with Operations.context(MigrationContext.configure(conn)):
                dispatch_migration.upgrade()
                migration = _migration()
                migration.upgrade()
                with pytest.raises(RuntimeError, match="predate"):
                    migration.downgrade()
            assert inspect(conn).has_table("execution_waits")
    finally:
        engine.dispose()


@pytest.mark.parametrize("column_ddl", [
    "dispatch_generation TEXT NOT NULL DEFAULT '0'",
    "dispatch_generation INTEGER DEFAULT 0",
    "dispatch_generation INTEGER NOT NULL",
])
def test_0213_rejects_incompatible_preexisting_generation_column(
        column_ddl: str) -> None:
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql(
                f"CREATE TABLE workflow_runs (id VARCHAR(36) PRIMARY KEY, "
                f"{column_ddl})")
            with pytest.raises(RuntimeError, match="dispatch_generation"):
                _migration()._validate_generation_column(
                    conn, "workflow_runs")
    finally:
        engine.dispose()


def test_0213_rejects_old_and_new_outbox_uniques_together() -> None:
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            WorkflowRun.__table__.create(conn)
            metadata = MetaData()
            outbox = ExecutionDispatchOutbox.__table__.to_metadata(metadata)
            outbox.append_constraint(UniqueConstraint(
                "tenant_id", "execution_kind", "execution_id",
                name="uq_execution_dispatch_outbox_execution"))
            outbox.create(conn)
            with Operations.context(MigrationContext.configure(conn)):
                with pytest.raises(RuntimeError, match="unique contract"):
                    _migration().upgrade()
    finally:
        engine.dispose()
