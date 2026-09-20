"""采购单执行状态与供应商确认。

Revision ID: 0055
Revises: 0054
Create Date: 2026-08-08
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0055"
down_revision: Union[str, None] = "0054"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    names = {c["name"] for c in inspect(op.get_bind()).get_columns(
        "erp_purchase_orders")}
    for name, typ, default in (
        ("supplier_offer_id", sa.String(36), ""),
        ("supplier_status", sa.String(24), "draft"),
    ):
        if name not in names:
            op.add_column("erp_purchase_orders", sa.Column(
                name, typ, nullable=False, server_default=default))
    names = {c["name"] for c in inspect(op.get_bind()).get_columns(
        "erp_purchase_orders")}
    for name in ("issued_at", "confirmed_at", "cancelled_at"):
        if name not in names:
            op.add_column("erp_purchase_orders", sa.Column(
                name, sa.DateTime(), nullable=True))


def downgrade() -> None:
    if op.get_bind().dialect.name == "sqlite":
        return
    names = {c["name"] for c in inspect(op.get_bind()).get_columns(
        "erp_purchase_orders")}
    for name in ("cancelled_at", "confirmed_at", "issued_at",
                 "supplier_status", "supplier_offer_id"):
        if name in names:
            op.drop_column("erp_purchase_orders", name)
