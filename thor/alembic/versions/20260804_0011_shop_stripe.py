"""shop stripe: products.payment_provider + orders.stripe_session_id

Revision ID: 0011
Revises: 0010
Create Date: 2026-08-04
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0011"
down_revision: Union[str, None] = "0010"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    pcols = {c["name"] for c in inspect(bind).get_columns("products")}
    if "payment_provider" not in pcols:
        op.add_column("products", sa.Column(
            "payment_provider", sa.String(16), nullable=False,
            server_default="waffo"))
    ocols = {c["name"] for c in inspect(bind).get_columns("orders")}
    if "stripe_session_id" not in ocols:
        op.add_column("orders", sa.Column(
            "stripe_session_id", sa.String(128), nullable=False,
            server_default=""))


def downgrade() -> None:
    op.drop_column("orders", "stripe_session_id")
    op.drop_column("products", "payment_provider")
