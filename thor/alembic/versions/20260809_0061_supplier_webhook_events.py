"""供应商物流 webhook 事件幂等记录。

Revision ID: 0061
Revises: 0060
Create Date: 2026-08-09
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect


revision: str = "0061"
down_revision: Union[str, None] = "0060"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    tables = inspect(op.get_bind()).get_table_names()
    if "erp_supplier_webhook_events" in tables:
        return
    op.create_table(
        "erp_supplier_webhook_events",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("supplier_id", sa.String(36), nullable=False, index=True),
        sa.Column("event_id", sa.String(128), nullable=False),
        sa.Column("event_type", sa.String(64), nullable=False,
                  server_default=""),
        sa.Column("payload_json", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False,
                  server_default="received", index=True),
        sa.Column("received_at", sa.DateTime(), nullable=False),
        sa.Column("processed_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint("tenant_id", "supplier_id", "event_id"),
    )
    op.create_index("ix_erp_supplier_webhook_events_tenant_status",
                    "erp_supplier_webhook_events",
                    ["tenant_id", "status", "received_at"])


def downgrade() -> None:
    if op.get_bind().dialect.name != "sqlite":
        tables = inspect(op.get_bind()).get_table_names()
        if "erp_supplier_webhook_events" in tables:
            op.drop_table("erp_supplier_webhook_events")
