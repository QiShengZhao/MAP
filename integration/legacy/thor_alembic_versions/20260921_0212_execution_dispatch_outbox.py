"""Add the durable local execution dispatch outbox."""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0212"
down_revision: Union[str, None] = "0211"
branch_labels: Union[str, Sequence[str], None] = None
depends_on = None

TABLE = "execution_dispatch_outbox"
MARKER = "execution_dispatch_outbox_0212_objects"
UNIQUE = "uq_execution_dispatch_outbox_execution"
SUCCESSOR_UNIQUE = "uq_execution_dispatch_outbox_generation"
INDEXES = {
    "ix_execution_dispatch_outbox_due": (
        "status", "available_at", "created_at"),
    "ix_execution_dispatch_outbox_tenant": ("tenant_id", "created_at"),
}
REQUIRED_COLUMNS = {
    "id", "tenant_id", "invocation_id", "execution_kind", "execution_id",
    "application_id", "resume", "status", "attempts", "available_at",
    "locked_at", "lock_token", "dispatched_at", "last_error", "created_at",
    "updated_at",
}


def _table_exists(bind, table: str) -> bool:
    return sa.inspect(bind).has_table(table)


def _columns(bind, table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(bind).get_columns(table)}


def _schema_contract_violations(bind) -> list[str]:
    inspector = sa.inspect(bind)
    violations = []
    columns = _columns(bind, TABLE)
    unique_columns = {
        tuple(constraint.get("column_names") or [])
        for constraint in inspector.get_unique_constraints(TABLE)
    }
    identity = ("tenant_id", "execution_kind", "execution_id")
    successor_identity = identity + ("dispatch_generation",)
    if "dispatch_generation" in columns:
        unique_contract_valid = (
            successor_identity in unique_columns
            and identity not in unique_columns
        )
    else:
        unique_contract_valid = (
            identity in unique_columns
            and successor_identity not in unique_columns
        )
    if not unique_contract_valid:
        violations.append("unique execution identity")
    if "dispatch_generation" in columns:
        generation = next(
            (item for item in inspector.get_columns(TABLE)
             if item["name"] == "dispatch_generation"),
            None,
        )
        default = str((generation or {}).get("default") or "").strip().lower()
        if (not generation
                or not isinstance(generation["type"], sa.Integer)
                or bool(generation.get("nullable"))
                or default not in {
                    "0", "'0'", '"0"', "(0)", "0::integer",
                    "'0'::integer",
                }):
            violations.append("dispatch generation")
    indexes = {
        index["name"]: tuple(index.get("column_names") or [])
        for index in inspector.get_indexes(TABLE)
    }
    for name, columns in INDEXES.items():
        if indexes.get(name) != columns:
            violations.append(f"index {name}")
    checks = {
        constraint.get("name")
        for constraint in inspector.get_check_constraints(TABLE)
    }
    for name in ("ck_execution_dispatch_outbox_kind",
                 "ck_execution_dispatch_outbox_status"):
        if name not in checks:
            violations.append(f"check {name}")
    return violations


def _mark(bind, key: str) -> None:
    bind.execute(
        sa.text(
            f"INSERT INTO {MARKER} (object_key) VALUES (:key) "
            "ON CONFLICT (object_key) DO NOTHING"),
        {"key": key})


def _marked(bind, key: str) -> bool:
    return bool(bind.execute(
        sa.text(f"SELECT 1 FROM {MARKER} WHERE object_key = :key"),
        {"key": key}).first())


def upgrade() -> None:
    bind = op.get_bind()
    if _table_exists(bind, MARKER):
        if not _marked(bind, "marker"):
            raise RuntimeError("0212 ownership marker is ambiguous; refusing upgrade")
    else:
        op.create_table(MARKER,
                        sa.Column("object_key", sa.String(128), primary_key=True))
        _mark(bind, "marker")

    if _table_exists(bind, TABLE):
        missing = REQUIRED_COLUMNS - _columns(bind, TABLE)
        if missing:
            raise RuntimeError(
                "0212 existing dispatch outbox is incompatible; missing "
                f"columns: {sorted(missing)}")
        violations = _schema_contract_violations(bind)
        if violations:
            raise RuntimeError(
                "0212 existing dispatch outbox violates schema contract: "
                f"{', '.join(violations)}")
        _mark(bind, "preexisting:table")
        return

    op.create_table(
        TABLE,
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("invocation_id", sa.String(36), nullable=False),
        sa.Column("execution_kind", sa.String(32), nullable=False),
        sa.Column("execution_id", sa.String(36), nullable=False),
        sa.Column("application_id", sa.String(128), nullable=False,
                  server_default=""),
        sa.Column("resume", sa.Boolean(), nullable=False,
                  server_default=sa.false()),
        sa.Column("status", sa.String(16), nullable=False,
                  server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("available_at", sa.DateTime(), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("locked_at", sa.DateTime(), nullable=True),
        sa.Column("lock_token", sa.String(36), nullable=False, server_default=""),
        sa.Column("dispatched_at", sa.DateTime(), nullable=True),
        sa.Column("last_error", sa.String(128), nullable=False,
                  server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.CheckConstraint("execution_kind IN ('run', 'workflow_run')",
                           name="ck_execution_dispatch_outbox_kind"),
        sa.CheckConstraint(
            "status IN ('pending', 'dispatching', 'dispatched', 'dead')",
            name="ck_execution_dispatch_outbox_status"),
        sa.UniqueConstraint("tenant_id", "execution_kind", "execution_id",
                            name=UNIQUE),
    )
    op.create_index("ix_execution_dispatch_outbox_due", TABLE,
                    INDEXES["ix_execution_dispatch_outbox_due"])
    op.create_index("ix_execution_dispatch_outbox_tenant", TABLE,
                    INDEXES["ix_execution_dispatch_outbox_tenant"])
    _mark(bind, "table")
    _mark(bind, "index:ix_execution_dispatch_outbox_due")
    _mark(bind, "index:ix_execution_dispatch_outbox_tenant")


def downgrade() -> None:
    bind = op.get_bind()
    if not _table_exists(bind, MARKER) or not _marked(bind, "marker"):
        raise RuntimeError("0212 ownership marker is missing; refusing downgrade")
    if _marked(bind, "preexisting:table"):
        raise RuntimeError("0212 dispatch outbox predates this migration; refusing downgrade")
    if not _marked(bind, "table"):
        raise RuntimeError("0212 table ownership is ambiguous; refusing downgrade")
    for name in ("ix_execution_dispatch_outbox_tenant",
                 "ix_execution_dispatch_outbox_due"):
        if _marked(bind, f"index:{name}"):
            op.drop_index(name, table_name=TABLE)
    op.drop_table(TABLE)
    op.drop_table(MARKER)
