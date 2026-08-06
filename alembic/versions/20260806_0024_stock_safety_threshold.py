"""add per-product and per-SKU safety stock thresholds

Revision ID: 0024
Revises: 0023
Create Date: 2026-08-06
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect


revision: str = "0024"
down_revision: Union[str, None] = "0023"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _add_threshold(table: str) -> None:
    bind = op.get_bind()
    columns = {column["name"] for column in inspect(bind).get_columns(table)}
    if "safety_stock" not in columns:
        op.add_column(
            table,
            sa.Column("safety_stock", sa.Integer(), nullable=False,
                      server_default=sa.text("5")),
        )
        op.create_index(f"ix_{table}_safety_stock", table, ["safety_stock"])


def upgrade() -> None:
    _add_threshold("products")
    _add_threshold("product_variants")


def downgrade() -> None:
    bind = op.get_bind()
    for table in ("product_variants", "products"):
        indexes = {index["name"] for index in inspect(bind).get_indexes(table)}
        if f"ix_{table}_safety_stock" in indexes:
            op.drop_index(f"ix_{table}_safety_stock", table_name=table)
        columns = {column["name"] for column in inspect(bind).get_columns(table)}
        if "safety_stock" in columns:
            op.drop_column(table, "safety_stock")
