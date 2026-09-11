"""Agent 编排（Workflow）与业务 MCP Server 配置。

Revision ID: 0067
Revises: 0066_purchase_inspection
Create Date: 2026-08-09
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect


revision: str = "0067"
down_revision: Union[str, None] = "0066"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(bind, name: str) -> bool:
    return name in inspect(bind).get_table_names()


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind, "workflow_defs"):
        op.create_table(
            "workflow_defs",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False,
                      index=True),
            sa.Column("name", sa.String(64), nullable=False),
            sa.Column("description", sa.Text(), nullable=False,
                      server_default=""),
            sa.Column("nodes", sa.JSON(), nullable=False,
                      server_default="[]"),
            sa.Column("edges", sa.JSON(), nullable=False,
                      server_default="[]"),
            sa.Column("enabled", sa.Boolean(), nullable=False,
                      server_default="1"),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
        op.create_unique_constraint("uq_workflow_defs_tenant_name",
                                    "workflow_defs",
                                    ["tenant_id", "name"])
    if not _has_table(bind, "workflow_runs"):
        op.create_table(
            "workflow_runs",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False,
                      index=True),
            sa.Column("workflow_id", sa.String(36), nullable=False,
                      index=True),
            sa.Column("status", sa.String(20), nullable=False,
                      server_default="queued", index=True),
            sa.Column("trigger", sa.String(16), nullable=False,
                      server_default="manual"),
            sa.Column("trigger_payload", sa.JSON(), nullable=False,
                      server_default="{}"),
            sa.Column("context", sa.JSON(), nullable=False,
                      server_default="{}"),
            sa.Column("requested_by", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("error", sa.Text(), nullable=False,
                      server_default=""),
            sa.Column("started_at", sa.DateTime(), nullable=True),
            sa.Column("finished_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      index=True),
        )
    if not _has_table(bind, "workflow_node_runs"):
        op.create_table(
            "workflow_node_runs",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False,
                      index=True),
            sa.Column("run_id", sa.String(36), nullable=False,
                      index=True),
            sa.Column("workflow_id", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("node_id", sa.String(64), nullable=False),
            sa.Column("node_name", sa.String(128), nullable=False,
                      server_default=""),
            sa.Column("node_type", sa.String(16), nullable=False,
                      server_default="agent"),
            sa.Column("status", sa.String(24), nullable=False,
                      server_default="pending", index=True),
            sa.Column("input", sa.JSON(), nullable=False,
                      server_default="{}"),
            sa.Column("output", sa.JSON(), nullable=False,
                      server_default="{}"),
            sa.Column("attempts", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("error", sa.Text(), nullable=False,
                      server_default=""),
            sa.Column("started_at", sa.DateTime(), nullable=True),
            sa.Column("finished_at", sa.DateTime(), nullable=True),
        )
        op.create_index("ix_wf_node_runs_run_node", "workflow_node_runs",
                        ["run_id", "node_id"])
    if not _has_table(bind, "mcp_server_defs"):
        op.create_table(
            "mcp_server_defs",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False,
                      index=True),
            sa.Column("name", sa.String(64), nullable=False),
            sa.Column("url", sa.String(255), nullable=False),
            sa.Column("headers", sa.JSON(), nullable=False,
                      server_default="{}"),
            sa.Column("timeout_seconds", sa.Integer(), nullable=False,
                      server_default="30"),
            sa.Column("enabled", sa.Boolean(), nullable=False,
                      server_default="1"),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
        op.create_unique_constraint("uq_mcp_server_defs_tenant_name",
                                    "mcp_server_defs",
                                    ["tenant_id", "name"])


def downgrade() -> None:
    if op.get_bind().dialect.name == "sqlite":
        return
    bind = op.get_bind()
    for table in ("mcp_server_defs", "workflow_node_runs",
                  "workflow_runs", "workflow_defs"):
        if _has_table(bind, table):
            op.drop_table(table)
