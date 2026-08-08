"""ERP 可审批补货计划。

Revision ID: 0046
Revises: 0045
Create Date: 2026-08-08
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0046"
down_revision: Union[str, None] = "0045"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if "erp_replenishment_plans" in inspect(bind).get_table_names():
        return
    op.create_table(
        "erp_replenishment_plans",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("product_id", sa.String(36), nullable=False, index=True),
        sa.Column("variant_id", sa.String(36), nullable=False,
                  server_default=""),
        sa.Column("status", sa.String(24), nullable=False,
                  server_default="draft", index=True),
        sa.Column("recommended_qty", sa.Integer(), nullable=False,
                  server_default="0"),
        sa.Column("available_stock", sa.Integer(), nullable=False,
                  server_default="0"),
        sa.Column("reserved_stock", sa.Integer(), nullable=False,
                  server_default="0"),
        sa.Column("on_order", sa.Integer(), nullable=False,
                  server_default="0"),
        sa.Column("forecast_daily", sa.Float(), nullable=False,
                  server_default="0"),
        sa.Column("reorder_point", sa.Integer(), nullable=False,
                  server_default="0"),
        sa.Column("confidence", sa.Float(), nullable=False,
                  server_default="0"),
        sa.Column("reason", sa.Text(), nullable=False, server_default=""),
        sa.Column("source_json", sa.JSON(), nullable=False),
        sa.Column("purchase_order_id", sa.String(36), nullable=False,
                  server_default=""),
        sa.Column("approved_by", sa.String(36), nullable=False,
                  server_default=""),
        sa.Column("approved_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Index("ix_erp_replenishment_plans_tenant_status",
                 "tenant_id", "status", "created_at"),
    )


def downgrade() -> None:
    if "erp_replenishment_plans" in inspect(op.get_bind()).get_table_names():
        op.drop_table("erp_replenishment_plans")
