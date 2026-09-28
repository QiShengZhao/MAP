"""Persist version lifecycle events in the Thor-owned platform database."""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from thor.core.db import RLS_SQL


revision: str = "0215"
down_revision: Union[str, None] = "0214"
branch_labels: Union[str, Sequence[str], None] = None
depends_on = None

TABLE = "version_operation_outbox"


def upgrade() -> None:
    bind = op.get_bind()
    if sa.inspect(bind).has_table(TABLE):
        raise RuntimeError(
            "version_operation_outbox already exists without revision 0215; "
            "refusing to adopt an unknown table")
    op.create_table(
        TABLE,
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("event_type", sa.String(64), nullable=False),
        sa.Column("aggregate_type", sa.String(64), nullable=False),
        sa.Column("aggregate_id", sa.String(255), nullable=False),
        sa.Column("idempotency_key", sa.String(255), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("trace_id", sa.String(64), nullable=False,
                  server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.UniqueConstraint("tenant_id", "idempotency_key",
                            name="uq_version_operation_outbox_key"),
    )
    op.create_index("ix_version_operation_outbox_tenant", TABLE,
                    ["tenant_id", "created_at"])
    if bind.dialect.name == "postgresql":
        op.execute(RLS_SQL)


def downgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(TABLE):
        raise RuntimeError("version_operation_outbox missing; refusing downgrade")
    if bind.execute(sa.text(f"SELECT 1 FROM {TABLE} LIMIT 1")).first():
        raise RuntimeError(
            "version_operation_outbox may contain unreplayed lifecycle events; "
            "refusing destructive downgrade")
    op.drop_index("ix_version_operation_outbox_tenant", table_name=TABLE)
    op.drop_table(TABLE)
