"""workflow 协同：workflow_defs.on_complete + workflow_runs 父引用列。

Revision ID: 0075
Revises: 0074_settlement_indexes
Create Date: 2026-08-09
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect


revision: str = "0075"
down_revision: Union[str, None] = "0074"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_column(bind, table: str, column: str) -> bool:
    return column in {c["name"] for c in inspect(bind).get_columns(table)}


def _has_index(bind, table: str, index: str) -> bool:
    return index in {i["name"] for i in inspect(bind).get_indexes(table)}


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_column(bind, "workflow_defs", "on_complete"):
        op.add_column("workflow_defs",
                      sa.Column("on_complete", sa.JSON(),
                                nullable=True))
    if not _has_column(bind, "workflow_runs", "parent_run_id"):
        op.add_column("workflow_runs",
                      sa.Column("parent_run_id", sa.String(36),
                                nullable=True))
        op.add_column("workflow_runs",
                      sa.Column("parent_node_id", sa.String(64),
                                nullable=True))
    if not _has_index(bind, "workflow_runs", "ix_workflow_runs_parent_run_id"):
        op.create_index("ix_workflow_runs_parent_run_id", "workflow_runs",
                        ["parent_run_id"])


def downgrade() -> None:
    bind = op.get_bind()
    if _has_index(bind, "workflow_runs", "ix_workflow_runs_parent_run_id"):
        op.drop_index("ix_workflow_runs_parent_run_id", "workflow_runs")
    if _has_column(bind, "workflow_runs", "parent_run_id"):
        op.drop_column("workflow_runs", "parent_run_id")
        op.drop_column("workflow_runs", "parent_node_id")
    if _has_column(bind, "workflow_defs", "on_complete"):
        op.drop_column("workflow_defs", "on_complete")
