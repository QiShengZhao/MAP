"""ops automation runs + fx rates

Revision ID: 0033
Revises: 0032
Create Date: 2026-08-07
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0033"
down_revision: Union[str, None] = "0032"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    tables = set(inspect(bind).get_table_names())
    if "ops_automation_runs" not in tables:
        op.create_table(
            "ops_automation_runs",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("kind", sa.String(32), nullable=False),
            sa.Column("status", sa.String(16), nullable=False,
                      server_default="running"),
            sa.Column("actions", sa.JSON(), nullable=False),
            sa.Column("error", sa.Text(), nullable=False, server_default=""),
            sa.Column("started_at", sa.DateTime(), nullable=False),
            sa.Column("finished_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_ops_automation_runs_tenant_id",
                        "ops_automation_runs", ["tenant_id"])
        op.create_index("ix_ops_automation_runs_kind_created",
                        "ops_automation_runs", ["kind", "created_at"])
        op.create_index("ix_ops_automation_runs_status",
                        "ops_automation_runs", ["status"])
    if "fx_rates" not in tables:
        op.create_table(
            "fx_rates",
            sa.Column("currency", sa.String(8), primary_key=True),
            sa.Column("rate_to_usd", sa.Float(), nullable=False,
                      server_default="1"),
            sa.Column("source", sa.String(32), nullable=False,
                      server_default="static"),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )


def downgrade() -> None:
    bind = op.get_bind()
    tables = set(inspect(bind).get_table_names())
    if "ops_automation_runs" in tables:
        op.drop_table("ops_automation_runs")
    if "fx_rates" in tables:
        op.drop_table("fx_rates")
