"""采购收货质检、批次和序列号。

Revision ID: 0066
Revises: 0065_merge_erp_shop
Create Date: 2026-08-09
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect


revision: str = "0066"
down_revision: Union[str, None] = "0065_merge_erp_shop"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    columns = {c["name"] for c in inspect(bind).get_columns(
        "erp_purchase_items")}
    for name in ("accepted_qty", "rejected_qty"):
        if name not in columns:
            op.add_column("erp_purchase_items", sa.Column(
                name, sa.Integer(), nullable=False, server_default="0"))
    op.execute(sa.text(
        "UPDATE erp_purchase_items SET accepted_qty = received_qty "
        "WHERE accepted_qty = 0 AND received_qty > 0"))
    if "erp_purchase_inspections" in inspect(bind).get_table_names():
        return
    op.create_table(
        "erp_purchase_inspections",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("purchase_order_id", sa.String(36), nullable=False,
                  index=True),
        sa.Column("purchase_item_id", sa.String(36), nullable=False,
                  index=True),
        sa.Column("status", sa.String(16), nullable=False,
                  server_default="accepted"),
        sa.Column("received_qty", sa.Integer(), nullable=False,
                  server_default="0"),
        sa.Column("accepted_qty", sa.Integer(), nullable=False,
                  server_default="0"),
        sa.Column("rejected_qty", sa.Integer(), nullable=False,
                  server_default="0"),
        sa.Column("lot_no", sa.String(128), nullable=False,
                  server_default=""),
        sa.Column("serial_numbers", sa.JSON(), nullable=False,
                  server_default="[]"),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
        sa.Column("inspected_by", sa.String(36), nullable=False,
                  server_default=""),
        sa.Column("inspected_at", sa.DateTime(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_erp_purchase_inspections_tenant_item",
                    "erp_purchase_inspections",
                    ["tenant_id", "purchase_item_id", "created_at"])


def downgrade() -> None:
    if op.get_bind().dialect.name == "sqlite":
        return
    bind = op.get_bind()
    if "erp_purchase_inspections" in inspect(bind).get_table_names():
        op.drop_table("erp_purchase_inspections")
    columns = {c["name"] for c in inspect(bind).get_columns(
        "erp_purchase_items")}
    for name in ("rejected_qty", "accepted_qty"):
        if name in columns:
            op.drop_column("erp_purchase_items", name)
