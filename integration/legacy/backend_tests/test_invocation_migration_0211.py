import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Column, MetaData, String, Table, create_engine, inspect


MIGRATION_PATH = (
    Path(__file__).resolve().parents[3]
    / "integration/legacy/thor_alembic_versions/20260921_0211_execution_invocations.py"
)


def _migration():
    assert MIGRATION_PATH.is_file(), (
        "M0 Invocation migration 0211 must be present in the Alembic chain"
    )
    spec = importlib.util.spec_from_file_location("invocation_0211", MIGRATION_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _bootstrap_execution_tables(bind) -> None:
    metadata = MetaData()
    metadata.create_all(
        bind,
        tables=[
            Table(
                "runs", metadata, Column("id", String(36), primary_key=True)
            ),
            Table(
                "workflow_runs", metadata, Column("id", String(36), primary_key=True)
            ),
        ],
    )


def test_0211_adds_execution_invocation_ledger_and_round_trips() -> None:
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            _bootstrap_execution_tables(conn)
            with Operations.context(MigrationContext.configure(conn)):
                migration = _migration()
                migration.upgrade()
                columns = {
                    column["name"]: column
                    for column in inspect(conn).get_columns("execution_invocations")
                }
                assert {
                    "id",
                    "tenant_id",
                    "root_invocation_id",
                    "parent_invocation_id",
                    "execution_kind",
                    "execution_id",
                    "application_id",
                    "environment",
                    "task_revision",
                    "target_kind",
                    "target_id",
                    "target_version",
                    "definition_digest",
                    "callsite_id",
                    "iteration_path",
                    "created_at",
                } <= set(columns)
                assert columns["parent_invocation_id"]["nullable"] is True
                assert "invocation_id" in {
                    column["name"] for column in inspect(conn).get_columns("runs")
                }
                assert "invocation_id" in {
                    column["name"]
                    for column in inspect(conn).get_columns("workflow_runs")
                }
                assert {
                    index["name"]: (
                        tuple(index["column_names"]), bool(index["unique"]))
                    for index in inspect(conn).get_indexes(
                        "execution_invocations")
                } == {
                    "ix_execution_invocations_execution": (
                        ("tenant_id", "execution_kind", "execution_id"), True),
                    "ix_execution_invocations_parent": (
                        ("parent_invocation_id",), False),
                    "ix_execution_invocations_tenant_root": (
                        ("tenant_id", "root_invocation_id"), False),
                }
                migration.downgrade()
                assert not inspect(conn).has_table("execution_invocations")
                assert "invocation_id" not in {
                    column["name"] for column in inspect(conn).get_columns("runs")
                }
                assert "invocation_id" not in {
                    column["name"]
                    for column in inspect(conn).get_columns("workflow_runs")
                }
    finally:
        engine.dispose()
