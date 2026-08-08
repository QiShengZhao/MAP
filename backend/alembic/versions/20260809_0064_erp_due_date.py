"""采购对账账期到期日。

Revision ID: 0064_erp_due_date
Revises: 0063
Create Date: 2026-08-09
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect


revision: str = "0064_erp_due_date"
down_revision: Union[str, None] = "0063"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    columns = {c["name"] for c in inspect(op.get_bind()).get_columns(
        "erp_purchase_reconciliations")}
    if "due_at" not in columns:
        op.add_column("erp_purchase_reconciliations", sa.Column(
            "due_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    if op.get_bind().dialect.name == "sqlite":
        return
    columns = {c["name"] for c in inspect(op.get_bind()).get_columns(
        "erp_purchase_reconciliations")}
    if "due_at" in columns:
        op.drop_column("erp_purchase_reconciliations", "due_at")
