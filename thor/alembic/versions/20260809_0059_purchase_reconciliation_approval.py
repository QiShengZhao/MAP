"""采购对账审批与付款状态。

Revision ID: 0059
Revises: 0058
Create Date: 2026-08-09
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect


revision: str = "0059"
down_revision: Union[str, None] = "0058"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    columns = {c["name"] for c in inspect(op.get_bind()).get_columns(
        "erp_purchase_reconciliations")}
    for name, typ, default in (
        ("approved_by", sa.String(36), ""),
        ("paid_by", sa.String(36), ""),
    ):
        if name not in columns:
            op.add_column("erp_purchase_reconciliations", sa.Column(
                name, typ, nullable=False, server_default=default))
    columns = {c["name"] for c in inspect(op.get_bind()).get_columns(
        "erp_purchase_reconciliations")}
    for name in ("approved_at", "paid_at"):
        if name not in columns:
            op.add_column("erp_purchase_reconciliations", sa.Column(
                name, sa.DateTime(), nullable=True))


def downgrade() -> None:
    if op.get_bind().dialect.name == "sqlite":
        return
    columns = {c["name"] for c in inspect(op.get_bind()).get_columns(
        "erp_purchase_reconciliations")}
    for name in ("paid_at", "approved_at", "paid_by", "approved_by"):
        if name in columns:
            op.drop_column("erp_purchase_reconciliations", name)
