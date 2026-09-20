"""shop round3: coupons / buyer addresses / refund requests / order discount

Revision ID: 0012
Revises: 0011
Create Date: 2026-08-04
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0012"
down_revision: Union[str, None] = "0011"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    tables = inspect(bind).get_table_names()

    if "shop_coupons" not in tables:
        op.create_table(
            "shop_coupons",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("code", sa.String(64), nullable=False,
                      unique=True, index=True),
            sa.Column("kind", sa.String(16), nullable=False,
                      server_default="percent"),
            sa.Column("value", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("min_subtotal_cents", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("max_uses", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("used_count", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("expires_at", sa.DateTime(), nullable=True),
            sa.Column("active", sa.Boolean(), nullable=False,
                      server_default=sa.true()),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.func.now()),
        )

    if "buyer_addresses" not in tables:
        op.create_table(
            "buyer_addresses",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("user_id", sa.String(36), nullable=False, index=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
            sa.Column("name", sa.String(128), nullable=False, server_default=""),
            sa.Column("phone", sa.String(32), nullable=False, server_default=""),
            sa.Column("country", sa.String(8), nullable=False, server_default=""),
            sa.Column("state", sa.String(64), nullable=False, server_default=""),
            sa.Column("city", sa.String(64), nullable=False, server_default=""),
            sa.Column("line1", sa.String(255), nullable=False, server_default=""),
            sa.Column("line2", sa.String(255), nullable=False, server_default=""),
            sa.Column("zip", sa.String(16), nullable=False, server_default=""),
            sa.Column("is_default", sa.Boolean(), nullable=False,
                      server_default=sa.false()),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False,
                      server_default=sa.func.now()),
        )

    if "refund_requests" not in tables:
        op.create_table(
            "refund_requests",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
            sa.Column("user_id", sa.String(36), nullable=False, index=True),
            sa.Column("order_id", sa.String(36),
                      sa.ForeignKey("orders.id"), nullable=False, index=True),
            sa.Column("reason", sa.Text(), nullable=False, server_default=""),
            sa.Column("status", sa.String(32), nullable=False,
                      server_default="pending", index=True),
            sa.Column("reviewed_by", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("reviewed_at", sa.DateTime(), nullable=True),
            sa.Column("refund_id", sa.String(64), nullable=False,
                      server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False,
                      server_default=sa.func.now()),
        )

    cols = {c["name"] for c in inspect(bind).get_columns("orders")}
    if "discount_cents" not in cols:
        op.add_column("orders", sa.Column(
            "discount_cents", sa.Integer(), nullable=False, server_default="0"))
    if "coupon_code" not in cols:
        op.add_column("orders", sa.Column(
            "coupon_code", sa.String(64), nullable=False, server_default=""))


def downgrade() -> None:
    op.drop_column("orders", "coupon_code")
    op.drop_column("orders", "discount_cents")
    op.drop_table("refund_requests")
    op.drop_table("buyer_addresses")
    op.drop_table("shop_coupons")
