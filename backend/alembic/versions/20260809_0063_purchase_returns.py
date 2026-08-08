"""采购退供记录与已退数量。

Revision ID: 0063
Revises: 0062
Create Date: 2026-08-09
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect


revision: str = "0063"
down_revision: Union[str, None] = "0062"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    columns = {c["name"] for c in inspect(bind).get_columns(
        "erp_purchase_items")}
    if "returned_qty" not in columns:
        op.add_column("erp_purchase_items", sa.Column(
            "returned_qty", sa.Integer(), nullable=False, server_default="0"))
    if "erp_purchase_returns" in inspect(bind).get_table_names():
        return
    op.create_table(
        "erp_purchase_returns",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("purchase_order_id", sa.String(36), nullable=False,
                  index=True),
        sa.Column("return_no", sa.String(40), nullable=False),
        sa.Column("status", sa.String(24), nullable=False,
                  server_default="completed"),
        sa.Column("reason", sa.Text(), nullable=False, server_default=""),
        sa.Column("items_json", sa.JSON(), nullable=False,
                  server_default="[]"),
        sa.Column("total_cents", sa.Integer(), nullable=False,
                  server_default="0"),
        sa.Column("created_by", sa.String(36), nullable=False,
                  server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("tenant_id", "return_no"),
    )
    op.create_index("ix_erp_purchase_returns_tenant_order",
                    "erp_purchase_returns",
                    ["tenant_id", "purchase_order_id", "created_at"])


def downgrade() -> None:
    if op.get_bind().dialect.name == "sqlite":
        return
    bind = op.get_bind()
    tables = inspect(bind).get_table_names()
    if "erp_purchase_returns" in tables:
        op.drop_table("erp_purchase_returns")
    columns = {c["name"] for c in inspect(bind).get_columns(
        "erp_purchase_items")}
    if "returned_qty" in columns:
        op.drop_column("erp_purchase_items", "returned_qty")
