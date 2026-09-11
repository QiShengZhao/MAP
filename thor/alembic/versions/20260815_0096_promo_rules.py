"""二期批次 C · C3-2：自动促销规则表。

C3-1 已抽出 apply_promos，但自动规则列表仍空。本级只建
``shop_promo_rules``：kind / payload / 窗口 / 叠加字段。求值器是 C3-3，
叠加是 C3-4——本切片加载后一律 0 折扣，券数学不变。

表跟 shop_coupons 走 ORDER 库。has_table 守卫：新库在 0001 就会按当时
ORM 元数据建出这张表，重复建会炸。

C1-4 的迁移是 0095；本文件 down_revision 钉在 0095，即使 0095 尚未
出现在本 worktree（并行落地）。

Revision ID: 0096
Revises: 0095
Create Date: 2026-08-15
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect, text

from thor_platform.db import RLS_SQL

revision: str = "0096"
down_revision: Union[str, None] = "0095"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = "shop_promo_rules"


def upgrade() -> None:
    bind = op.get_bind()
    if inspect(bind).has_table(_TABLE):
        return
    op.create_table(
        _TABLE,
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("name", sa.String(128), nullable=False, server_default=""),
        sa.Column("kind", sa.String(16), nullable=False,
                  server_default="threshold"),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("stack_group", sa.String(64), nullable=False,
                  server_default=""),
        sa.Column("exclusive", sa.Boolean(), nullable=False,
                  server_default=sa.false()),
        sa.Column("starts_at", sa.DateTime(), nullable=True),
        sa.Column("ends_at", sa.DateTime(), nullable=True),
        sa.Column("priority", sa.Integer(), nullable=False,
                  server_default="100"),
        sa.Column("active", sa.Boolean(), nullable=False,
                  server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    if bind.dialect.name == "postgresql":
        op.execute(text(RLS_SQL))


def downgrade() -> None:
    bind = op.get_bind()
    if not inspect(bind).has_table(_TABLE):
        return
    op.drop_table(_TABLE)
