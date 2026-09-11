"""add analytics_events table for unified shopfront + ERP tracking.

0001 用 Base.metadata.create_all 建当前模型全部表（AnalyticsEvent 已在
模型中），全新库跑到本迁移时 analytics_events 往往已存在，必须做存在性判断。

Revision ID: 0080
Revises: 0079
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0080"
down_revision: Union[str, None] = "0079"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(bind, name: str) -> bool:
    return name in inspect(bind).get_table_names()


def upgrade() -> None:
    bind = op.get_bind()
    if _has_table(bind, "analytics_events"):
        return
    op.create_table(
        "analytics_events",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False,
                  server_default="", index=True),
        sa.Column("source", sa.String(16), nullable=False, index=True),
        sa.Column("event", sa.String(32), nullable=False, index=True),
        sa.Column("actor", sa.String(128), nullable=False, server_default=""),
        sa.Column("session_id", sa.String(64), nullable=False,
                  server_default="", index=True),
        sa.Column("path", sa.String(255), nullable=False, server_default=""),
        sa.Column("meta", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False, index=True),
    )
    op.create_index("ix_analytics_events_source_event_created",
                    "analytics_events", ["source", "event", "created_at"])
    op.create_index("ix_analytics_events_tenant_created",
                    "analytics_events", ["tenant_id", "created_at"])


def downgrade() -> None:
    op.drop_table("analytics_events")
