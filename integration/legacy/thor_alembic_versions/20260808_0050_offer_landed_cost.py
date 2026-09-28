"""供应商报价落地成本与质量评分。

Revision ID: 0050
Revises: 0049
Create Date: 2026-08-08
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0050"
down_revision: Union[str, None] = "0049"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    names = {c["name"] for c in inspect(op.get_bind()).get_columns(
        "erp_supplier_offers")}
    columns = [
        ("shipping_cost_cents", sa.Integer(), "0"),
        ("tax_cost_cents", sa.Integer(), "0"),
        ("landed_cost_cents", sa.Integer(), "0"),
        ("fx_rate_to_usd", sa.Float(), "1"),
        ("quality_score", sa.Float(), "0"),
    ]
    for name, typ, default in columns:
        if name not in names:
            op.add_column("erp_supplier_offers", sa.Column(
                name, typ, nullable=False, server_default=default))


def downgrade() -> None:
    if op.get_bind().dialect.name == "sqlite":
        return
    names = {c["name"] for c in inspect(op.get_bind()).get_columns(
        "erp_supplier_offers")}
    for name in ("quality_score", "fx_rate_to_usd", "landed_cost_cents",
                 "tax_cost_cents", "shipping_cost_cents"):
        if name in names:
            op.drop_column("erp_supplier_offers", name)
