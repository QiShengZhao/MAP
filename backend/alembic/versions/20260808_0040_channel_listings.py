"""ERP 渠道刊登当前状态。

Revision ID: 0040
Revises: 0039
Create Date: 2026-08-08
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0040"
down_revision: Union[str, None] = "0039"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if "erp_channel_listings" in inspect(bind).get_table_names():
        return
    op.create_table(
        "erp_channel_listings",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("product_id", sa.String(36), nullable=False, index=True),
        sa.Column("channel", sa.String(32), nullable=False,
                  server_default="self"),
        sa.Column("status", sa.String(24), nullable=False,
                  server_default="draft", index=True),
        sa.Column("external_id", sa.String(128), nullable=False,
                  server_default=""),
        sa.Column("last_synced_at", sa.DateTime(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=False, server_default=""),
        sa.Column("metadata_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("tenant_id", "product_id", "channel"),
        sa.Index("ix_erp_channel_listings_tenant_status",
                 "tenant_id", "status", "updated_at"),
    )


def downgrade() -> None:
    if "erp_channel_listings" in inspect(op.get_bind()).get_table_names():
        op.drop_table("erp_channel_listings")
