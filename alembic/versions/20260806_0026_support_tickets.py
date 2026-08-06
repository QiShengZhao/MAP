"""add tenant support tickets

Revision ID: 0026
Revises: 0025
Create Date: 2026-08-06
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect


revision: str = "0026"
down_revision: Union[str, None] = "0025"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 0001 用 Base.metadata.create_all 建当前模型的全部表，全新库跑到这里时
    # support_tickets 已经存在，无判断的 create_table 会直接炸掉整条迁移链
    # （CI 的 "Apply migrations" 就是这样红的）。仓库其余迁移都带这个判断。
    if "support_tickets" in inspect(op.get_bind()).get_table_names():
        return

    op.create_table(
        "support_tickets",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("user_id", sa.String(36), nullable=False),
        sa.Column("subject", sa.String(255), nullable=False),
        sa.Column("status", sa.String(16), nullable=False,
                  server_default="open"),
        sa.Column("priority", sa.String(16), nullable=False,
                  server_default="normal"),
        sa.Column("messages", sa.JSON(), nullable=False,
                  server_default=sa.text("'[]'")),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_support_tickets_tenant_id", "support_tickets",
                    ["tenant_id"])
    op.create_index("ix_support_tickets_user_id", "support_tickets",
                    ["user_id"])
    op.create_index("ix_support_tickets_status", "support_tickets", ["status"])


def downgrade() -> None:
    if "support_tickets" not in inspect(op.get_bind()).get_table_names():
        return
    op.drop_index("ix_support_tickets_status", table_name="support_tickets")
    op.drop_index("ix_support_tickets_user_id", table_name="support_tickets")
    op.drop_index("ix_support_tickets_tenant_id", table_name="support_tickets")
    op.drop_table("support_tickets")
