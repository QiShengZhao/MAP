"""shop funnel events table

Revision ID: 0030
Revises: 0029
Create Date: 2026-08-07

商城转化漏斗埋点表。注意：tracking_events 是物流轨迹，不能复用。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0030"
down_revision: Union[str, None] = "0029"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if "shop_funnel_events" in inspect(bind).get_table_names():
        return
    op.create_table(
        "shop_funnel_events",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("event", sa.String(32), nullable=False),
        sa.Column("session_id", sa.String(64), nullable=False,
                  server_default=""),
        sa.Column("product_id", sa.String(36), nullable=False,
                  server_default=""),
        sa.Column("order_id", sa.String(36), nullable=False,
                  server_default=""),
        sa.Column("path", sa.String(255), nullable=False, server_default=""),
        sa.Column("meta", sa.JSON(), nullable=False,
                  server_default=sa.text("'{}'")),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_shop_funnel_events_tenant_id",
                    "shop_funnel_events", ["tenant_id"])
    op.create_index("ix_shop_funnel_events_event",
                    "shop_funnel_events", ["event"])
    op.create_index("ix_shop_funnel_events_session_id",
                    "shop_funnel_events", ["session_id"])
    op.create_index("ix_shop_funnel_events_created_at",
                    "shop_funnel_events", ["created_at"])


def downgrade() -> None:
    bind = op.get_bind()
    if "shop_funnel_events" in inspect(bind).get_table_names():
        op.drop_table("shop_funnel_events")
