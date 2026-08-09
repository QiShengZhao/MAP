"""商家提现单增加 external_ref（支付机构交易号）。

Revision ID: 0073
Revises: 0072b_workflow_node_iter
Create Date: 2026-08-09
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect


revision: str = "0073"
down_revision: Union[str, None] = "0072b"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_column(bind, table: str, column: str) -> bool:
    cols = [c["name"] for c in inspect(bind).get_columns(table)]
    return column in cols


def upgrade() -> None:
    bind = op.get_bind()
    if _has_column(bind, "seller_payouts", "external_ref"):
        return
    if bind.dialect.name == "sqlite":
        # SQLite 不支持 ALTER ADD COLUMN 带 server_default 以外的复杂场景，
        # 但本列无默认值约束问题，直接加即可。
        op.add_column("seller_payouts",
                      sa.Column("external_ref", sa.String(128),
                                nullable=False, server_default=""))
    else:
        op.add_column("seller_payouts",
                      sa.Column("external_ref", sa.String(128),
                                nullable=False, server_default=""))


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        return
    if _has_column(bind, "seller_payouts", "external_ref"):
        op.drop_column("seller_payouts", "external_ref")
