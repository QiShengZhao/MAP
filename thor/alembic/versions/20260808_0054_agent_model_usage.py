"""Agent 模型调用元数据。

Revision ID: 0054
Revises: 0053
Create Date: 2026-08-08
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0054"
down_revision: Union[str, None] = "0053"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    names = {c["name"] for c in inspect(op.get_bind()).get_columns(
        "erp_agent_runs")}
    if "planner_meta" not in names:
        op.add_column("erp_agent_runs", sa.Column(
            "planner_meta", sa.JSON(), nullable=False))


def downgrade() -> None:
    if op.get_bind().dialect.name != "sqlite":
        names = {c["name"] for c in inspect(op.get_bind()).get_columns(
            "erp_agent_runs")}
        if "planner_meta" in names:
            op.drop_column("erp_agent_runs", "planner_meta")
