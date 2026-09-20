"""shop: 退货单 RMA（退款与退货闭环）

Revision ID: 0021
Revises: 0020
Create Date: 2026-08-05
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0021"
down_revision: Union[str, None] = "0020"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

INDEXED = ("tenant_id", "user_id", "order_id", "status", "created_at")


def upgrade() -> None:
    bind = op.get_bind()
    if "return_requests" in inspect(bind).get_table_names():
        return
    op.create_table(
        "return_requests",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("user_id", sa.String(36), nullable=False,
                  server_default=""),
        sa.Column("order_id", sa.String(36), nullable=False),
        sa.Column("rma_no", sa.String(32), nullable=False),
        sa.Column("status", sa.String(16), nullable=False,
                  server_default="requested"),
        sa.Column("reason", sa.Text(), nullable=False, server_default=""),
        sa.Column("items", sa.JSON(), nullable=True),
        sa.Column("refund_amount_cents", sa.Integer(), nullable=False,
                  server_default="0"),
        sa.Column("restock", sa.Boolean(), nullable=False,
                  server_default=sa.true()),
        sa.Column("return_address", sa.JSON(), nullable=True),
        sa.Column("carrier", sa.String(64), nullable=False, server_default=""),
        sa.Column("tracking_no", sa.String(128), nullable=False,
                  server_default=""),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
        sa.Column("refund_id", sa.String(64), nullable=False,
                  server_default=""),
        sa.Column("reviewed_by", sa.String(36), nullable=False,
                  server_default=""),
        sa.Column("approved_at", sa.DateTime(), nullable=True),
        sa.Column("shipped_at", sa.DateTime(), nullable=True),
        sa.Column("received_at", sa.DateTime(), nullable=True),
        sa.Column("refunded_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False,
                  server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False,
                  server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["order_id"], ["orders.id"]),
        sa.UniqueConstraint("rma_no", name="uq_return_requests_rma_no"),
    )
    for col in INDEXED:
        op.create_index(f"ix_return_requests_{col}", "return_requests", [col])


def downgrade() -> None:
    bind = op.get_bind()
    if "return_requests" not in inspect(bind).get_table_names():
        return
    for col in INDEXED:
        op.drop_index(f"ix_return_requests_{col}",
                      table_name="return_requests")
    op.drop_table("return_requests")
