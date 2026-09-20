"""补货计划绑定供应商报价。

Revision ID: 0049
Revises: 0048
Create Date: 2026-08-08
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0049"
down_revision: Union[str, None] = "0048"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _add(name: str, column: sa.Column) -> None:
    cols = {c["name"] for c in inspect(op.get_bind()).get_columns(name)}
    if column.name not in cols:
        op.add_column(name, column)


def upgrade() -> None:
    _add("erp_replenishment_plans", sa.Column(
        "supplier_offer_id", sa.String(36), nullable=False,
        server_default=""))
    _add("erp_replenishment_plans", sa.Column(
        "supplier_score", sa.Float(), nullable=False, server_default="0"))
    _add("erp_replenishment_plans", sa.Column(
        "supplier_reason", sa.Text(), nullable=False, server_default=""))


def downgrade() -> None:
    if op.get_bind().dialect.name == "sqlite":
        return
    cols = {c["name"] for c in inspect(op.get_bind()).get_columns(
        "erp_replenishment_plans")}
    for name in ("supplier_reason", "supplier_score", "supplier_offer_id"):
        if name in cols:
            op.drop_column("erp_replenishment_plans", name)
