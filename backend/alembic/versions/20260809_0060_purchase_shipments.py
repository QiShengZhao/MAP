"""采购供应商发货单与物流状态。

Revision ID: 0060
Revises: 0059
Create Date: 2026-08-09
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect


revision: str = "0060"
down_revision: Union[str, None] = "0059"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    tables = inspect(op.get_bind()).get_table_names()
    if "erp_purchase_shipments" in tables:
        return
    op.create_table(
        "erp_purchase_shipments",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("purchase_order_id", sa.String(36), nullable=False,
                  index=True),
        sa.Column("carrier", sa.String(64), nullable=False,
                  server_default=""),
        sa.Column("tracking_no", sa.String(128), nullable=False),
        sa.Column("status", sa.String(24), nullable=False,
                  server_default="in_transit", index=True),
        sa.Column("shipped_at", sa.DateTime(), nullable=False),
        sa.Column("delivered_at", sa.DateTime(), nullable=True),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("tenant_id", "tracking_no"),
    )
    op.create_index("ix_erp_purchase_shipments_tenant_status",
                    "erp_purchase_shipments",
                    ["tenant_id", "status", "created_at"])


def downgrade() -> None:
    if op.get_bind().dialect.name != "sqlite":
        tables = inspect(op.get_bind()).get_table_names()
        if "erp_purchase_shipments" in tables:
            op.drop_table("erp_purchase_shipments")
