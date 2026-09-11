"""waffo pancake billing fields on billing_accounts

Revision ID: 0008
Revises: 0007
Create Date: 2026-08-04
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0008"
down_revision: Union[str, None] = "0007"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    existing = {c["name"] for c in inspect(bind).get_columns("billing_accounts")}
    if "waffo_order_id" not in existing:
        op.add_column("billing_accounts", sa.Column(
            "waffo_order_id", sa.String(64), nullable=False,
            server_default=""))
    if "waffo_product_id" not in existing:
        op.add_column("billing_accounts", sa.Column(
            "waffo_product_id", sa.String(64), nullable=False,
            server_default=""))


def downgrade() -> None:
    op.drop_column("billing_accounts", "waffo_product_id")
    op.drop_column("billing_accounts", "waffo_order_id")
