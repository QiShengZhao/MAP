"""ERP Agent 长期记忆。

Revision ID: 0052
Revises: 0051
Create Date: 2026-08-08
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0052"
down_revision: Union[str, None] = "0051"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if "erp_agent_memories" in inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "erp_agent_memories",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("agent_type", sa.String(64), nullable=False, index=True),
        sa.Column("scope_key", sa.String(255), nullable=False, index=True),
        sa.Column("memory_type", sa.String(32), nullable=False,
                  server_default="observation"),
        sa.Column("content_json", sa.JSON(), nullable=False),
        sa.Column("importance", sa.Integer(), nullable=False,
                  server_default="1"),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Index("ix_erp_agent_memories_scope_time", "tenant_id", "agent_type",
                 "scope_key", "created_at"),
    )


def downgrade() -> None:
    if "erp_agent_memories" in inspect(op.get_bind()).get_table_names():
        op.drop_table("erp_agent_memories")
