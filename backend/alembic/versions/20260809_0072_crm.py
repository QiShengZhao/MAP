"""ERP CRM（跨境 B2B 客户管理 + Agent 智能）：联系人 / 互动 / 任务。

Revision ID: 0072
Revises: 0071
Create Date: 2026-08-09
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect


revision: str = "0072"
down_revision: Union[str, None] = "0071"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(bind, name: str) -> bool:
    return name in inspect(bind).get_table_names()


def upgrade() -> None:
    bind = op.get_bind()

    if not _has_table(bind, "crm_contacts"):
        op.create_table(
            "crm_contacts",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
            sa.Column("name", sa.String(128), nullable=False, server_default=""),
            sa.Column("company", sa.String(160), nullable=False, server_default=""),
            sa.Column("email", sa.String(255), nullable=False, server_default=""),
            sa.Column("phone", sa.String(64), nullable=False, server_default=""),
            sa.Column("country", sa.String(64), nullable=False, server_default=""),
            sa.Column("language", sa.String(16), nullable=False, server_default="en"),
            sa.Column("timezone", sa.String(48), nullable=False, server_default="UTC"),
            sa.Column("currency", sa.String(8), nullable=False, server_default="USD"),
            sa.Column("tags", sa.JSON(), nullable=False),
            sa.Column("segment", sa.String(48), nullable=False, server_default=""),
            sa.Column("lifetime_value_cents", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("order_count", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("last_order_at", sa.DateTime(), nullable=True),
            sa.Column("health_score", sa.Integer(), nullable=False,
                      server_default="100"),
            sa.Column("ai_summary", sa.Text(), nullable=False, server_default=""),
            sa.Column("status", sa.String(24), nullable=False, server_default="lead",
                      index=True),
            sa.Column("note", sa.Text(), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False, index=True),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )

    if not _has_table(bind, "crm_interactions"):
        op.create_table(
            "crm_interactions",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
            sa.Column("contact_id", sa.String(36), nullable=False, index=True),
            sa.Column("channel", sa.String(24), nullable=False, server_default="note"),
            sa.Column("direction", sa.String(16), nullable=False, server_default="out"),
            sa.Column("summary", sa.Text(), nullable=False, server_default=""),
            sa.Column("sentiment", sa.String(16), nullable=False, server_default=""),
            sa.Column("agent_drafted", sa.Boolean(), nullable=False,
                      server_default=sa.false()),
            sa.Column("created_at", sa.DateTime(), nullable=False, index=True),
        )
        op.create_index("ix_crm_interactions_tenant_contact",
                        "crm_interactions", ["tenant_id", "contact_id"])

    if not _has_table(bind, "crm_tasks"):
        op.create_table(
            "crm_tasks",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
            sa.Column("contact_id", sa.String(36), nullable=False, index=True),
            sa.Column("task_type", sa.String(32), nullable=False,
                      server_default="follow_up"),
            sa.Column("priority", sa.String(16), nullable=False,
                      server_default="normal"),
            sa.Column("due_at", sa.DateTime(), nullable=True),
            sa.Column("done", sa.Boolean(), nullable=False, server_default=sa.false(),
                      index=True),
            sa.Column("note", sa.Text(), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False, index=True),
        )
        op.create_index("ix_crm_tasks_tenant_done", "crm_tasks",
                        ["tenant_id", "done"])


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        return
    for t in ("crm_tasks", "crm_interactions", "crm_contacts"):
        if _has_table(bind, t):
            op.drop_table(t)
