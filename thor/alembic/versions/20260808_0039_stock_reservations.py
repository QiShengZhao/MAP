"""商品与 SKU 的显式库存预占字段。

Revision ID: 0039
Revises: 0038
Create Date: 2026-08-08
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0039"
down_revision: Union[str, None] = "0038"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _add_if_missing(table: str) -> None:
    columns = {c["name"] for c in inspect(op.get_bind()).get_columns(table)}
    if "reserved_stock" not in columns:
        op.add_column(
            table,
            sa.Column("reserved_stock", sa.Integer(), nullable=False,
                      server_default="0"))


def upgrade() -> None:
    _add_if_missing("products")
    _add_if_missing("product_variants")


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        return
    for table in ("product_variants", "products"):
        columns = {c["name"] for c in inspect(bind).get_columns(table)}
        if "reserved_stock" in columns:
            op.drop_column(table, "reserved_stock")
