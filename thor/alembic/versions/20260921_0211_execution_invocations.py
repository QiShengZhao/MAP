"""Add the immutable local execution invocation ledger."""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0211"
down_revision: Union[str, None] = "0210"
branch_labels: Union[str, Sequence[str], None] = None
depends_on = None

TABLE = "execution_invocations"
MARKER = "execution_invocation_0211_objects"
LINKED_TABLES = ("runs", "workflow_runs")
INDEXES = {
    "ix_execution_invocations_tenant_root": ("tenant_id", "root_invocation_id"),
    "ix_execution_invocations_parent": ("parent_invocation_id",),
    "ix_execution_invocations_execution": (
        "tenant_id",
        "execution_kind",
        "execution_id",
    ),
}
REQUIRED_COLUMNS = {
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
}


def _has_table(bind, name: str) -> bool:
    return sa.inspect(bind).has_table(name)


def _columns(bind, table: str) -> dict[str, dict]:
    return {column["name"]: column for column in sa.inspect(bind).get_columns(table)}


def _mark(bind, key: str) -> None:
    bind.execute(
        sa.text(
            f"INSERT INTO {MARKER} (object_key) VALUES (:key) "
            "ON CONFLICT (object_key) DO NOTHING"
        ),
        {"key": key},
    )


def _marked(bind, key: str) -> bool:
    return bool(
        bind.execute(
            sa.text(f"SELECT 1 FROM {MARKER} WHERE object_key = :key"),
            {"key": key},
        ).first()
    )


def _has_preexisting_marker(bind) -> bool:
    return bool(
        bind.execute(
            sa.text(
                f"SELECT 1 FROM {MARKER} "
                "WHERE object_key LIKE 'preexisting:%' LIMIT 1"
            )
        ).first()
    )


def _index_map(bind) -> dict[str, tuple[tuple[str, ...], bool]]:
    return {
        str(index["name"]): (tuple(index.get("column_names") or ()), bool(index.get("unique")))
        for index in sa.inspect(bind).get_indexes(TABLE)
        if index.get("name")
    }


def _assert_existing_table_definition(bind) -> None:
    missing = REQUIRED_COLUMNS - set(_columns(bind, TABLE))
    if missing:
        raise RuntimeError(
            "0211 execution_invocations existing table is incompatible; "
            f"missing columns: {sorted(missing)}"
        )


def _add_link_column(bind, table: str) -> None:
    columns = _columns(bind, table)
    if "invocation_id" not in columns:
        op.add_column(table, sa.Column("invocation_id", sa.String(36), nullable=True))
        _mark(bind, f"column:{table}:invocation_id")
        return
    column = columns["invocation_id"]
    if not isinstance(column["type"], sa.String) or column["type"].length != 36:
        raise RuntimeError(
            f"0211 {table}.invocation_id definition mismatch; refusing upgrade"
        )
    _mark(bind, f"preexisting:column:{table}:invocation_id")


def upgrade() -> None:
    bind = op.get_bind()
    for table in LINKED_TABLES:
        if not _has_table(bind, table):
            raise RuntimeError(f"0211 target table {table} is missing; refusing upgrade")

    if _has_table(bind, MARKER):
        if not _marked(bind, "__marker_table_created__"):
            raise RuntimeError("0211 ownership marker is ambiguous; refusing upgrade")
    else:
        op.create_table(MARKER, sa.Column("object_key", sa.String(128), primary_key=True))
        _mark(bind, "__marker_table_created__")

    if not _has_table(bind, TABLE):
        op.create_table(
            TABLE,
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("root_invocation_id", sa.String(36), nullable=False),
            sa.Column("parent_invocation_id", sa.String(36), nullable=True),
            sa.Column("execution_kind", sa.String(32), nullable=False),
            sa.Column("execution_id", sa.String(36), nullable=False),
            sa.Column("application_id", sa.String(128), nullable=False, server_default=""),
            sa.Column("environment", sa.String(64), nullable=False, server_default=""),
            sa.Column("task_revision", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("target_kind", sa.String(32), nullable=False),
            sa.Column("target_id", sa.String(128), nullable=False),
            sa.Column("target_version", sa.String(128), nullable=False, server_default=""),
            sa.Column("definition_digest", sa.String(128), nullable=False, server_default=""),
            sa.Column("callsite_id", sa.String(128), nullable=False, server_default=""),
            sa.Column("iteration_path", sa.String(512), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.CheckConstraint(
                "execution_kind IN ('run', 'workflow_run')",
                name="ck_execution_invocations_execution_kind",
            ),
            sa.CheckConstraint(
                "target_kind IN ('agent', 'workflow')",
                name="ck_execution_invocations_target_kind",
            ),
        )
        _mark(bind, f"table:{TABLE}")
    else:
        _assert_existing_table_definition(bind)
        _mark(bind, f"preexisting:table:{TABLE}")

    for table in LINKED_TABLES:
        _add_link_column(bind, table)

    indexes = _index_map(bind)
    for name, columns in INDEXES.items():
        expected_unique = name == "ix_execution_invocations_execution"
        current = indexes.get(name)
        if current is None:
            op.create_index(name, TABLE, list(columns), unique=expected_unique)
            _mark(bind, f"index:{name}")
        elif current != (columns, expected_unique):
            raise RuntimeError(f"0211 index {name} definition mismatch; refusing upgrade")
        else:
            _mark(bind, f"preexisting:index:{name}")


def downgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind, MARKER):
        raise RuntimeError("0211 ownership marker is missing; refusing downgrade")
    if _has_preexisting_marker(bind):
        raise RuntimeError("0211 ownership is ambiguous; refusing downgrade")

    for name, columns in INDEXES.items():
        if not _marked(bind, f"index:{name}"):
            raise RuntimeError(f"0211 index ownership is ambiguous for {name}")
        current = _index_map(bind).get(name)
        expected_unique = name == "ix_execution_invocations_execution"
        if current != (columns, expected_unique):
            raise RuntimeError(f"0211 index {name} definition changed; refusing downgrade")

    for table in LINKED_TABLES:
        key = f"column:{table}:invocation_id"
        if not _marked(bind, key):
            raise RuntimeError(f"0211 column ownership is ambiguous for {table}")
        if "invocation_id" not in _columns(bind, table):
            raise RuntimeError(f"0211 {table}.invocation_id is missing; refusing downgrade")

    if not _marked(bind, f"table:{TABLE}"):
        raise RuntimeError("0211 table ownership is ambiguous; refusing downgrade")
    _assert_existing_table_definition(bind)

    for table in reversed(LINKED_TABLES):
        with op.batch_alter_table(table) as batch:
            batch.drop_column("invocation_id")
    for name in reversed(tuple(INDEXES)):
        op.drop_index(name, table_name=TABLE)
    op.drop_table(TABLE)
    if _marked(bind, "__marker_table_created__"):
        op.drop_table(MARKER)
