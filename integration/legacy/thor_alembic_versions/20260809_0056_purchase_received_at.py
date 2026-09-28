"""记录采购单实际完整收货时间。

Revision ID: 0056
Revises: 0055
Create Date: 2026-08-09
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect


revision: str = "0056"
down_revision: Union[str, None] = "0055"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    columns = {c["name"] for c in inspect(op.get_bind()).get_columns(
        "erp_purchase_orders")}
    if "received_at" not in columns:
        op.add_column("erp_purchase_orders", sa.Column(
            "received_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    if op.get_bind().dialect.name == "sqlite":
        return
    columns = {c["name"] for c in inspect(op.get_bind()).get_columns(
        "erp_purchase_orders")}
    if "received_at" in columns:
        op.drop_column("erp_purchase_orders", "received_at")
