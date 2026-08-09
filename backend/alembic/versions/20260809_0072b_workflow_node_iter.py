"""workflow_node_runs 增加 iter 列（循环节点实例轮次）。

Revision ID: 0072b
Revises: 0072_crm
Create Date: 2026-08-09
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect


revision: str = "0072b"
down_revision: Union[str, None] = "0072"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_column(bind, table: str, column: str) -> bool:
    return column in {c["name"] for c in inspect(bind).get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    if _has_column(bind, "workflow_node_runs", "iter"):
        return
    op.add_column("workflow_node_runs",
                  sa.Column("iter", sa.Integer(), nullable=False,
                            server_default="0"))


def downgrade() -> None:
    bind = op.get_bind()
    if not _has_column(bind, "workflow_node_runs", "iter"):
        return
    op.drop_column("workflow_node_runs", "iter")
