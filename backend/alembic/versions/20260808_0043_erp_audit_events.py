"""ERP 高风险操作审计。

Revision ID: 0043
Revises: 0042
Create Date: 2026-08-08
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0043"
down_revision: Union[str, None] = "0042"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if "erp_audit_events" in inspect(bind).get_table_names():
        return
    op.create_table(
        "erp_audit_events",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("actor_id", sa.String(36), nullable=False, index=True),
        sa.Column("action", sa.String(64), nullable=False, index=True),
        sa.Column("entity_type", sa.String(64), nullable=False,
                  server_default=""),
        sa.Column("entity_id", sa.String(64), nullable=False,
                  server_default=""),
        sa.Column("before_json", sa.JSON(), nullable=False),
        sa.Column("after_json", sa.JSON(), nullable=False),
        sa.Column("metadata_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False, index=True),
        sa.Index("ix_erp_audit_events_tenant_created",
                 "tenant_id", "created_at"),
    )


def downgrade() -> None:
    if "erp_audit_events" in inspect(op.get_bind()).get_table_names():
        op.drop_table("erp_audit_events")
