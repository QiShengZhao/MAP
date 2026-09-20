"""二期批次 C · C1-4：站内搜索同义词表。

``shop_search_synonyms (tenant_id, term, aliases[])`` 属 CATALOG 库。
查询命中 term 或任一 alias 时，展开为原文 + term + 全部 alias。

has_table 守卫：0001 按当时 ORM 元数据建表，新库跑到本级时表可能已在。
PostgreSQL 建表后重跑 RLS_SQL（与其它 catalog 店铺表一致）。

Revision ID: 0095
Revises: 0094
Create Date: 2026-08-15
"""
from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy import inspect, text

from thor_platform.db import RLS_SQL

revision: str = "0095"
down_revision: Union[str, None] = "0094"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = "shop_search_synonyms"


def apply_upgrade(bind) -> None:
    """Idempotent create; skip when the table already exists."""
    if inspect(bind).has_table(_TABLE):
        return
    sa.Table(
        _TABLE,
        sa.MetaData(),
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("term", sa.String(128), nullable=False),
        sa.Column("aliases", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("tenant_id", "term",
                            name="uq_shop_search_synonyms_tenant_term"),
    ).create(bind)
    if bind.dialect.name == "postgresql":
        bind.execute(text(RLS_SQL))


def apply_downgrade(bind) -> None:
    if not inspect(bind).has_table(_TABLE):
        return
    sa.Table(_TABLE, sa.MetaData()).drop(bind)


def upgrade() -> None:
    from alembic import op
    apply_upgrade(op.get_bind())


def downgrade() -> None:
    from alembic import op
    apply_downgrade(op.get_bind())
