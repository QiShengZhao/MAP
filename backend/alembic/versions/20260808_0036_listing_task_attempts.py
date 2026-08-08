"""刊登任务执行元数据与重试支持。

Revision ID: 0036
Revises: 0035
Create Date: 2026-08-08
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0036"
down_revision: Union[str, None] = "0035"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _add(table: str, column: sa.Column) -> None:
    names = {c["name"] for c in inspect(op.get_bind()).get_columns(table)}
    if column.name not in names:
        op.add_column(table, column)


def upgrade() -> None:
    _add("erp_listing_tasks", sa.Column("attempts", sa.Integer(),
                                        nullable=False, server_default="0"))
    _add("erp_listing_tasks", sa.Column("max_attempts", sa.Integer(),
                                        nullable=False, server_default="3"))
    _add("erp_listing_tasks", sa.Column("last_started_at", sa.DateTime(),
                                        nullable=True))
    _add("erp_listing_tasks", sa.Column("completed_at", sa.DateTime(),
                                        nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        return
    names = {c["name"] for c in inspect(bind).get_columns(
        "erp_listing_tasks")}
    for name in ("completed_at", "last_started_at", "max_attempts", "attempts"):
        if name in names:
            op.drop_column("erp_listing_tasks", name)
