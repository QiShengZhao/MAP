"""Add generation-aware dispatch and durable execution waits."""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0213"
down_revision: Union[str, None] = "0212"
branch_labels: Union[str, Sequence[str], None] = None
depends_on = None

WAIT_TABLE = "execution_waits"
OUTBOX_TABLE = "execution_dispatch_outbox"
RUN_TABLE = "workflow_runs"
MARKER = "execution_waits_0213_objects"
OLD_UNIQUE = "uq_execution_dispatch_outbox_execution"
NEW_UNIQUE = "uq_execution_dispatch_outbox_generation"
WAIT_INDEXES = {
    "ix_execution_waits_child": (
        "tenant_id", "child_execution_kind", "child_execution_id"),
    "ix_execution_waits_parent_status": (
        "tenant_id", "parent_execution_id", "status"),
    "ix_execution_waits_recovery": (
        "status", "deadline_at", "created_at"),
}
WAIT_CHECKS = {
    "ck_execution_waits_parent_kind",
    "ck_execution_waits_child_kind",
    "ck_execution_waits_status",
}
WAIT_COLUMNS = {
    "id", "tenant_id", "invocation_id", "parent_execution_kind",
    "parent_execution_id", "parent_node_id", "child_execution_kind",
    "child_execution_id", "status", "resume_generation", "deadline_at",
    "result_status", "result", "error", "settled_at", "consumed_at",
    "created_at", "updated_at",
}


def _table_exists(bind, table: str) -> bool:
    return sa.inspect(bind).has_table(table)


def _columns(bind, table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(bind).get_columns(table)}


def _unique_columns(bind, table: str) -> dict[str, tuple[str, ...]]:
    return {
        str(item.get("name") or ""): tuple(item.get("column_names") or [])
        for item in sa.inspect(bind).get_unique_constraints(table)
    }


def _default_is_zero(value) -> bool:
    normalized = str(value or "").strip().lower()
    return normalized in {
        "0", "'0'", '"0"', "(0)", "0::integer", "'0'::integer",
    }


def _validate_generation_column(bind, table: str) -> None:
    column = next(
        (item for item in sa.inspect(bind).get_columns(table)
         if item["name"] == "dispatch_generation"),
        None,
    )
    if (not column
            or not isinstance(column["type"], sa.Integer)
            or bool(column.get("nullable"))
            or not _default_is_zero(column.get("default"))):
        raise RuntimeError(
            f"0213 existing {table}.dispatch_generation is incompatible")


def _mark(bind, key: str) -> None:
    bind.execute(sa.text(
        f"INSERT INTO {MARKER} (object_key) VALUES (:key) "
        "ON CONFLICT (object_key) DO NOTHING"), {"key": key})


def _marked(bind, key: str) -> bool:
    return bool(bind.execute(sa.text(
        f"SELECT 1 FROM {MARKER} WHERE object_key = :key"),
        {"key": key}).first())


def _validate_wait_table(bind) -> None:
    missing = WAIT_COLUMNS - _columns(bind, WAIT_TABLE)
    if missing:
        raise RuntimeError(
            "0213 existing execution waits are incompatible; missing "
            f"columns: {sorted(missing)}")
    uniques = set(_unique_columns(bind, WAIT_TABLE).values())
    if (("invocation_id",) not in uniques
            or ("tenant_id", "parent_execution_kind",
                "parent_execution_id", "parent_node_id") not in uniques):
        raise RuntimeError(
            "0213 existing execution waits violate unique constraints")
    indexes = {
        item["name"]: tuple(item.get("column_names") or [])
        for item in sa.inspect(bind).get_indexes(WAIT_TABLE)
    }
    if any(indexes.get(name) != columns
           for name, columns in WAIT_INDEXES.items()):
        raise RuntimeError("0213 existing execution waits violate indexes")
    checks = {
        str(item.get("name") or "")
        for item in sa.inspect(bind).get_check_constraints(WAIT_TABLE)
    }
    if not WAIT_CHECKS.issubset(checks):
        raise RuntimeError(
            "0213 existing execution waits violate check constraints")


def upgrade() -> None:
    bind = op.get_bind()
    if _table_exists(bind, MARKER):
        if not _marked(bind, "marker"):
            raise RuntimeError(
                "0213 ownership marker is ambiguous; refusing upgrade")
    else:
        op.create_table(
            MARKER,
            sa.Column("object_key", sa.String(128), primary_key=True))
        _mark(bind, "marker")

    for table in (RUN_TABLE, OUTBOX_TABLE):
        if not _table_exists(bind, table):
            raise RuntimeError(f"0213 requires predecessor table {table}")

    if "dispatch_generation" not in _columns(bind, RUN_TABLE):
        op.add_column(
            RUN_TABLE,
            sa.Column("dispatch_generation", sa.Integer(), nullable=False,
                      server_default="0"))
        _mark(bind, f"column:{RUN_TABLE}.dispatch_generation")
    else:
        _validate_generation_column(bind, RUN_TABLE)
        _mark(bind, f"preexisting:column:{RUN_TABLE}.dispatch_generation")

    if "dispatch_generation" not in _columns(bind, OUTBOX_TABLE):
        op.add_column(
            OUTBOX_TABLE,
            sa.Column("dispatch_generation", sa.Integer(), nullable=False,
                      server_default="0"))
        _mark(bind, f"column:{OUTBOX_TABLE}.dispatch_generation")
    else:
        _validate_generation_column(bind, OUTBOX_TABLE)
        _mark(bind, f"preexisting:column:{OUTBOX_TABLE}.dispatch_generation")

    uniques = _unique_columns(bind, OUTBOX_TABLE)
    old_columns = ("tenant_id", "execution_kind", "execution_id")
    new_columns = old_columns + ("dispatch_generation",)
    if uniques.get(NEW_UNIQUE) == new_columns:
        if old_columns in set(uniques.values()):
            raise RuntimeError(
                "0213 dispatch outbox unique contract is incompatible")
        _mark(bind, f"preexisting:constraint:{NEW_UNIQUE}")
    elif uniques.get(OLD_UNIQUE) == old_columns:
        if new_columns in set(uniques.values()):
            raise RuntimeError(
                "0213 dispatch outbox unique contract is incompatible")
        with op.batch_alter_table(OUTBOX_TABLE) as batch:
            batch.drop_constraint(OLD_UNIQUE, type_="unique")
            batch.create_unique_constraint(NEW_UNIQUE, list(new_columns))
        _mark(bind, f"constraint:{NEW_UNIQUE}")
        _mark(bind, f"replaced:constraint:{OLD_UNIQUE}")
    else:
        raise RuntimeError(
            "0213 dispatch outbox unique contract is incompatible")

    if _table_exists(bind, WAIT_TABLE):
        _validate_wait_table(bind)
        _mark(bind, f"preexisting:table:{WAIT_TABLE}")
        return

    op.create_table(
        WAIT_TABLE,
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("invocation_id", sa.String(36), nullable=False),
        sa.Column("parent_execution_kind", sa.String(32), nullable=False),
        sa.Column("parent_execution_id", sa.String(36), nullable=False),
        sa.Column("parent_node_id", sa.String(128), nullable=False),
        sa.Column("child_execution_kind", sa.String(32), nullable=False),
        sa.Column("child_execution_id", sa.String(36), nullable=False),
        sa.Column("status", sa.String(16), nullable=False,
                  server_default="pending"),
        sa.Column("resume_generation", sa.Integer(), nullable=False,
                  server_default="0"),
        sa.Column("deadline_at", sa.DateTime(), nullable=True),
        sa.Column("result_status", sa.String(32), nullable=False,
                  server_default=""),
        sa.Column("result", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("error", sa.Text(), nullable=False, server_default=""),
        sa.Column("settled_at", sa.DateTime(), nullable=True),
        sa.Column("consumed_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.CheckConstraint(
            "parent_execution_kind IN ('run', 'workflow_run')",
            name="ck_execution_waits_parent_kind"),
        sa.CheckConstraint(
            "child_execution_kind IN ('run', 'workflow_run')",
            name="ck_execution_waits_child_kind"),
        sa.CheckConstraint(
            "status IN ('pending', 'ready', 'consumed', 'cancelled')",
            name="ck_execution_waits_status"),
        sa.UniqueConstraint(
            "invocation_id", name="uq_execution_waits_invocation"),
        sa.UniqueConstraint(
            "tenant_id", "parent_execution_kind", "parent_execution_id",
            "parent_node_id", name="uq_execution_waits_parent_node"),
    )
    for name, columns in WAIT_INDEXES.items():
        op.create_index(name, WAIT_TABLE, columns)
        _mark(bind, f"index:{name}")
    _mark(bind, f"table:{WAIT_TABLE}")


def downgrade() -> None:
    bind = op.get_bind()
    if not _table_exists(bind, MARKER) or not _marked(bind, "marker"):
        raise RuntimeError(
            "0213 ownership marker is ambiguous; refusing downgrade")
    if _marked(bind, f"preexisting:table:{WAIT_TABLE}"):
        raise RuntimeError(
            "0213 execution waits predate this migration; refusing downgrade")
    if _marked(bind, f"table:{WAIT_TABLE}") and _table_exists(bind, WAIT_TABLE):
        for name in reversed(tuple(WAIT_INDEXES)):
            if _marked(bind, f"index:{name}"):
                op.drop_index(name, table_name=WAIT_TABLE)
        op.drop_table(WAIT_TABLE)

    if _marked(bind, f"constraint:{NEW_UNIQUE}"):
        with op.batch_alter_table(OUTBOX_TABLE) as batch:
            batch.drop_constraint(NEW_UNIQUE, type_="unique")
            batch.create_unique_constraint(
                OLD_UNIQUE,
                ["tenant_id", "execution_kind", "execution_id"])

    for table in (OUTBOX_TABLE, RUN_TABLE):
        key = f"column:{table}.dispatch_generation"
        if _marked(bind, key) and "dispatch_generation" in _columns(bind, table):
            with op.batch_alter_table(table) as batch:
                batch.drop_column("dispatch_generation")
    op.drop_table(MARKER)
