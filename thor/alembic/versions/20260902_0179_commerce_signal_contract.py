"""Add the versioned CommerceSignal envelope to ORDER analytics authority.

The table is already the durable ``analytics_events`` authority and is copied
to ODS by the existing analytics ingest.  This revision extends that table;
it does not create a second event bus or signal store.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect


revision: str = "0179"
down_revision: Union[str, None] = "0178"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_COLUMNS = {
    "env": sa.Column("env", sa.String(8), nullable=False,
                     server_default="prod"),
    "actor_scope": sa.Column("actor_scope", sa.String(24), nullable=False,
                              server_default="anonymous"),
    "locale": sa.Column("locale", sa.String(16), nullable=False,
                         server_default=""),
    "context": sa.Column("context", sa.JSON(), nullable=False,
                          server_default=sa.text("'{}'")),
    "occurred_at": sa.Column("occurred_at", sa.DateTime(), nullable=False,
                              server_default=sa.text("CURRENT_TIMESTAMP")),
    "consent": sa.Column("consent", sa.String(24), nullable=False,
                          server_default="unknown"),
    "source_version": sa.Column("source_version", sa.String(32),
                                 nullable=False, server_default="legacy:v1"),
    "schema_version": sa.Column("schema_version", sa.Integer(),
                                 nullable=False, server_default="1"),
    "event_version": sa.Column("event_version", sa.Integer(),
                                nullable=False, server_default="1"),
    # NULL is intentional: old unkeyed events must not all collide on the
    # tenant/idempotency unique constraint.
    "idempotency_key": sa.Column("idempotency_key", sa.String(128),
                                  nullable=True),
    "signal_fingerprint": sa.Column("signal_fingerprint", sa.String(64),
                                     nullable=False, server_default=""),
}


def upgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)
    if not inspector.has_table("analytics_events"):
        # 0080 owns creation of the authority.  A migration must fail closed
        # rather than silently create a parallel signal table.
        raise RuntimeError("analytics_events authority is missing")
    present = {col["name"] for col in inspector.get_columns("analytics_events")}
    with op.batch_alter_table("analytics_events") as batch:
        for name, column in _COLUMNS.items():
            if name not in present:
                batch.add_column(column)
        constraints = {
            item.get("name") for item in inspector.get_unique_constraints(
                "analytics_events")
        }
        if "uq_analytics_events_tenant_idempotency" not in constraints:
            batch.create_unique_constraint(
                "uq_analytics_events_tenant_idempotency",
                ["tenant_id", "idempotency_key"],
            )
    # Indexes are intentionally tenant/env/occurred_at to keep reads scoped.
    existing_indexes = {item["name"] for item in inspect(bind).get_indexes(
        "analytics_events")}
    if "ix_analytics_events_tenant_env_occurred" not in existing_indexes:
        op.create_index("ix_analytics_events_tenant_env_occurred",
                        "analytics_events", ["tenant_id", "env", "occurred_at"])


def downgrade() -> None:
    bind = op.get_bind()
    if not inspect(bind).has_table("analytics_events"):
        return
    indexes = {item["name"] for item in inspect(bind).get_indexes(
        "analytics_events")}
    # SQLAlchemy's model metadata also names per-column indexes for env and
    # occurred_at.  Drop them before SQLite's batch rebuild removes columns.
    for name in ("ix_analytics_events_tenant_env_occurred",
                 "ix_analytics_events_env", "ix_analytics_events_occurred_at"):
        if name in indexes:
            op.drop_index(name, table_name="analytics_events")
    with op.batch_alter_table("analytics_events") as batch:
        batch.drop_constraint("uq_analytics_events_tenant_idempotency",
                              type_="unique")
        for name in reversed(tuple(_COLUMNS)):
            if name in {col["name"] for col in inspect(bind).get_columns(
                    "analytics_events")}:  # pragma: no branch - migration guard
                batch.drop_column(name)
