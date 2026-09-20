"""Agent 运行可观测性。

Revision ID: 0053
Revises: 0052
Create Date: 2026-08-08
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0053"
down_revision: Union[str, None] = "0052"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    names = {c["name"] for c in inspect(op.get_bind()).get_columns(
        "erp_agent_runs")}
    for name, typ, default in (
        ("duration_ms", sa.Integer(), "0"),
        ("planner_used", sa.Boolean(), "false"),
        ("fallback_used", sa.Boolean(), "true"),
    ):
        if name not in names:
            op.add_column("erp_agent_runs", sa.Column(
                name, typ, nullable=False, server_default=default))


def downgrade() -> None:
    if op.get_bind().dialect.name == "sqlite":
        return
    names = {c["name"] for c in inspect(op.get_bind()).get_columns(
        "erp_agent_runs")}
    for name in ("fallback_used", "planner_used", "duration_ms"):
        if name in names:
            op.drop_column("erp_agent_runs", name)
