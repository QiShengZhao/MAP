"""add an explicit test-order marker

Revision ID: 0023
Revises: 0022
Create Date: 2026-08-06
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect


revision: str = "0023"
down_revision: Union[str, None] = "0022"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    columns = {column["name"] for column in inspect(bind).get_columns("orders")}
    if "is_test" not in columns:
        op.add_column(
            "orders",
            sa.Column(
                "is_test",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            ),
        )
        op.create_index("ix_orders_is_test", "orders", ["is_test"])


def downgrade() -> None:
    bind = op.get_bind()
    indexes = {index["name"] for index in inspect(bind).get_indexes("orders")}
    if "ix_orders_is_test" in indexes:
        op.drop_index("ix_orders_is_test", table_name="orders")
    columns = {column["name"] for column in inspect(bind).get_columns("orders")}
    if "is_test" in columns:
        op.drop_column("orders", "is_test")
