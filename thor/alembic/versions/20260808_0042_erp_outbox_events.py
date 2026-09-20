"""ERP 领域事件 outbox。

Revision ID: 0042
Revises: 0041
Create Date: 2026-08-08
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0042"
down_revision: Union[str, None] = "0041"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if "erp_outbox_events" in inspect(bind).get_table_names():
        return
    op.create_table(
        "erp_outbox_events",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("event_type", sa.String(64), nullable=False, index=True),
        sa.Column("aggregate_type", sa.String(64), nullable=False,
                  server_default=""),
        sa.Column("aggregate_id", sa.String(64), nullable=False,
                  server_default=""),
        sa.Column("idempotency_key", sa.String(255), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False,
                  server_default="pending", index=True),
        sa.Column("attempts", sa.Integer(), nullable=False,
                  server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False,
                  server_default="12"),
        sa.Column("available_at", sa.DateTime(), nullable=False),
        sa.Column("locked_at", sa.DateTime(), nullable=True),
        sa.Column("published_at", sa.DateTime(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("tenant_id", "idempotency_key"),
        sa.Index("ix_erp_outbox_events_status_available",
                 "status", "available_at", "created_at"),
    )


def downgrade() -> None:
    if "erp_outbox_events" in inspect(op.get_bind()).get_table_names():
        op.drop_table("erp_outbox_events")
