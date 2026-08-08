"""供应商跟进任务队列。

Revision ID: 0057
Revises: 0056
Create Date: 2026-08-09
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect


revision: str = "0057"
down_revision: Union[str, None] = "0056"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    tables = inspect(op.get_bind()).get_table_names()
    if "erp_supplier_follow_up_tasks" in tables:
        return
    op.create_table(
        "erp_supplier_follow_up_tasks",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("run_id", sa.String(36), nullable=False, index=True),
        sa.Column("purchase_order_id", sa.String(36), nullable=False,
                  index=True),
        sa.Column("supplier_id", sa.String(36), nullable=False,
                  server_default=""),
        sa.Column("provider", sa.String(32), nullable=False,
                  server_default="manual"),
        sa.Column("status", sa.String(24), nullable=False,
                  server_default="queued", index=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False,
                  server_default="5"),
        sa.Column("available_at", sa.DateTime(), nullable=False),
        sa.Column("request_json", sa.JSON(), nullable=False),
        sa.Column("result_json", sa.JSON(), nullable=False),
        sa.Column("last_error", sa.Text(), nullable=False,
                  server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("tenant_id", "run_id"),
    )
    op.create_index("ix_erp_supplier_follow_up_tasks_tenant_status",
                    "erp_supplier_follow_up_tasks",
                    ["tenant_id", "status", "created_at"])


def downgrade() -> None:
    if op.get_bind().dialect.name != "sqlite":
        tables = inspect(op.get_bind()).get_table_names()
        if "erp_supplier_follow_up_tasks" in tables:
            op.drop_table("erp_supplier_follow_up_tasks")
