"""ERP Agent 运行、工具动作、审批和供应源快照。

Revision ID: 0047
Revises: 0046
Create Date: 2026-08-08
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0047"
down_revision: Union[str, None] = "0046"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _create(name: str, *columns, **kwargs) -> None:
    if name not in inspect(op.get_bind()).get_table_names():
        op.create_table(name, *columns, **kwargs)


def upgrade() -> None:
    _create(
        "erp_source_snapshots",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("source_channel", sa.String(32), nullable=False, index=True),
        sa.Column("external_product_id", sa.String(128), nullable=False,
                  index=True),
        sa.Column("offer_id", sa.String(128), nullable=False,
                  server_default=""),
        sa.Column("seller_id", sa.String(128), nullable=False,
                  server_default=""),
        sa.Column("source_url", sa.String(1024), nullable=False,
                  server_default=""),
        sa.Column("snapshot_hash", sa.String(128), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False,
                  server_default="captured", index=True),
        sa.Column("product_id", sa.String(36), nullable=False,
                  server_default=""),
        sa.Column("captured_at", sa.DateTime(), nullable=False, index=True),
        sa.UniqueConstraint("tenant_id", "source_channel",
                            "external_product_id", "snapshot_hash"),
        sa.Index("ix_erp_source_snapshots_tenant_source", "tenant_id",
                 "source_channel", "captured_at"),
    )
    _create(
        "erp_agent_runs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("agent_type", sa.String(64), nullable=False, index=True),
        sa.Column("status", sa.String(32), nullable=False,
                  server_default="planned", index=True),
        sa.Column("intent", sa.Text(), nullable=False, server_default=""),
        sa.Column("idempotency_key", sa.String(255), nullable=False,
                  server_default=""),
        sa.Column("requested_by", sa.String(36), nullable=False,
                  server_default=""),
        sa.Column("input_json", sa.JSON(), nullable=False),
        sa.Column("plan_json", sa.JSON(), nullable=False),
        sa.Column("output_json", sa.JSON(), nullable=False),
        sa.Column("error", sa.Text(), nullable=False, server_default=""),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("tenant_id", "idempotency_key"),
        sa.Index("ix_erp_agent_runs_tenant_status", "tenant_id", "status",
                 "created_at"),
    )
    _create(
        "erp_agent_actions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("run_id", sa.String(36), nullable=False, index=True),
        sa.Column("tool_name", sa.String(96), nullable=False, index=True),
        sa.Column("risk_level", sa.String(16), nullable=False,
                  server_default="low"),
        sa.Column("status", sa.String(24), nullable=False,
                  server_default="proposed", index=True),
        sa.Column("requires_approval", sa.Boolean(), nullable=False,
                  server_default=sa.text("false")),
        sa.Column("idempotency_key", sa.String(255), nullable=False,
                  server_default=""),
        sa.Column("input_json", sa.JSON(), nullable=False),
        sa.Column("output_json", sa.JSON(), nullable=False),
        sa.Column("error", sa.Text(), nullable=False, server_default=""),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Index("ix_erp_agent_actions_run_created", "run_id", "created_at"),
    )
    _create(
        "erp_agent_approvals",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("run_id", sa.String(36), nullable=False, index=True),
        sa.Column("action_id", sa.String(36), nullable=False, index=True),
        sa.Column("status", sa.String(16), nullable=False,
                  server_default="pending", index=True),
        sa.Column("requested_by", sa.String(36), nullable=False,
                  server_default=""),
        sa.Column("reviewed_by", sa.String(36), nullable=False,
                  server_default=""),
        sa.Column("reason", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("reviewed_at", sa.DateTime(), nullable=True),
        sa.Index("ix_erp_agent_approvals_tenant_status", "tenant_id", "status",
                 "created_at"),
    )


def downgrade() -> None:
    bind = op.get_bind()
    for name in ("erp_agent_approvals", "erp_agent_actions", "erp_agent_runs",
                 "erp_source_snapshots"):
        if name in inspect(bind).get_table_names():
            op.drop_table(name)
