"""二期批次 C · C0：搜索词独立落表。

``analytics_events.meta.query`` 已经在记搜索，但那是看板用的 JSON 埋点：
没有 ``env``、没有 ``results_count``、query 埋在 JSON 里。选品 agent 要
回答的是「用户搜了什么而目录里没有」（``results_count=0``），那种查询
扫 JSON 扫不起。

本表跟漏斗走 ORDER 库。写入点复用 ``POST /v1/shop/track``，不在 catalog
里写——catalog 不允许直查外域表（test_db_boundaries）。

``results_count`` 默认 -1（未知）。0 是「零命中」，二者绝不能混。

Revision ID: 0092
Revises: 0091
Create Date: 2026-08-14
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect, text

from thor_platform.db import RLS_SQL

revision: str = "0092"
down_revision: Union[str, None] = "0091"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = "shop_search_queries"


def upgrade() -> None:
    bind = op.get_bind()
    if inspect(bind).has_table(_TABLE):
        return
    op.create_table(
        _TABLE,
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("env", sa.String(8), nullable=False, server_default="prod"),
        sa.Column("session_id", sa.String(64), nullable=False,
                  server_default=""),
        sa.Column("query", sa.String(128), nullable=False, server_default=""),
        sa.Column("query_norm", sa.String(128), nullable=False,
                  server_default=""),
        sa.Column("results_count", sa.Integer(), nullable=False,
                  server_default="-1"),
        sa.Column("clicked_product_id", sa.String(36), nullable=False,
                  server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_shop_search_queries_tenant_env_created", _TABLE,
                    ["tenant_id", "env", "created_at"])
    op.create_index("ix_shop_search_queries_tenant_norm", _TABLE,
                    ["tenant_id", "query_norm"])
    op.create_index("ix_shop_search_queries_session_id", _TABLE,
                    ["session_id"])
    op.create_index("ix_shop_search_queries_created_at", _TABLE,
                    ["created_at"])
    if bind.dialect.name == "postgresql":
        op.execute(text(RLS_SQL))


def downgrade() -> None:
    bind = op.get_bind()
    if not inspect(bind).has_table(_TABLE):
        return
    op.drop_index("ix_shop_search_queries_created_at", table_name=_TABLE)
    op.drop_index("ix_shop_search_queries_session_id", table_name=_TABLE)
    op.drop_index("ix_shop_search_queries_tenant_norm", table_name=_TABLE)
    op.drop_index("ix_shop_search_queries_tenant_env_created",
                  table_name=_TABLE)
    op.drop_table(_TABLE)
