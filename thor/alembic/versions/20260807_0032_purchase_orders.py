"""purchase orders for stock replenishment

Revision ID: 0032
Revises: 0031
Create Date: 2026-08-07
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0032"
down_revision: Union[str, None] = "0031"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    tables = set(inspect(bind).get_table_names())
    if "purchase_orders" not in tables:
        op.create_table(
            "purchase_orders",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("po_no", sa.String(32), nullable=False),
            sa.Column("supplier", sa.String(255), nullable=False,
                      server_default=""),
            sa.Column("status", sa.String(16), nullable=False,
                      server_default="draft"),
            sa.Column("expected_at", sa.DateTime(), nullable=True),
            sa.Column("received_at", sa.DateTime(), nullable=True),
            sa.Column("note", sa.Text(), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_purchase_orders_tenant_id", "purchase_orders",
                        ["tenant_id"])
        op.create_index("ix_purchase_orders_po_no", "purchase_orders",
                        ["po_no"], unique=True)
        op.create_index("ix_purchase_orders_status", "purchase_orders",
                        ["status"])
    if "purchase_order_lines" not in tables:
        op.create_table(
            "purchase_order_lines",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("po_id", sa.String(36), nullable=False),
            sa.Column("product_id", sa.String(36), nullable=False),
            sa.Column("variant_id", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("qty", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("received_qty", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("unit_cost_cents", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_purchase_order_lines_po", "purchase_order_lines",
                        ["po_id"])
        op.create_index("ix_purchase_order_lines_product_id",
                        "purchase_order_lines", ["product_id"])


def downgrade() -> None:
    bind = op.get_bind()
    tables = set(inspect(bind).get_table_names())
    if "purchase_order_lines" in tables:
        op.drop_table("purchase_order_lines")
    if "purchase_orders" in tables:
        op.drop_table("purchase_orders")
