"""Reliable order-owned handoff to the ERP inventory RPC."""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

from thor_platform.db import RLS_SQL


revision: str = "0129"
down_revision: Union[str, None] = "0128"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if inspect(op.get_bind()).has_table("order_erp_stock_outbox"):
        return
    op.create_table(
        "order_erp_stock_outbox",
        sa.Column("id", sa.String(36), nullable=False),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("order_id", sa.String(64), nullable=False),
        sa.Column("operation_key", sa.String(96), nullable=False,
                  server_default="default"),
        sa.Column("product_id", sa.String(36), nullable=False),
        sa.Column("variant_id", sa.String(36), nullable=False,
                  server_default=""),
        sa.Column("qty", sa.Integer(), nullable=False),
        sa.Column("mtype", sa.String(16), nullable=False),
        sa.Column("reason", sa.String(128), nullable=False,
                  server_default=""),
        sa.Column("status", sa.String(16), nullable=False,
                  server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False,
                  server_default="0"),
        sa.Column("available_at", sa.DateTime(), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("last_error", sa.Text(), nullable=False,
                  server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "order_id", "operation_key",
                            "product_id", "variant_id", "mtype",
                            name="uq_order_erp_stock_outbox_line"),
    )
    op.create_index("ix_order_erp_stock_outbox_pending",
                    "order_erp_stock_outbox", ["status", "available_at"])
    op.create_index("ix_order_erp_stock_outbox_tenant_id",
                    "order_erp_stock_outbox", ["tenant_id"])
    op.create_index("ix_order_erp_stock_outbox_order_id",
                    "order_erp_stock_outbox", ["order_id"])
    op.create_index("ix_order_erp_stock_outbox_available_at",
                    "order_erp_stock_outbox", ["available_at"])
    op.create_index("ix_order_erp_stock_outbox_status",
                    "order_erp_stock_outbox", ["status"])
    if op.get_bind().dialect.name == "postgresql":
        op.execute(RLS_SQL)


def downgrade() -> None:
    if inspect(op.get_bind()).has_table("order_erp_stock_outbox"):
        op.drop_table("order_erp_stock_outbox")
