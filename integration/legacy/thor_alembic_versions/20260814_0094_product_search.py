"""二期批次 C · C1：商品站内搜索（pg_trgm + generated tsvector）。

PostgreSQL：启用 pg_trgm，给 products.name / description 建 GIN trgm 索引，
并加 STORED 生成列 search_vector（name + description + tags 拼接）+ GIN。

SQLite 测试库没有这些能力——upgrade 必须 no-op，查询走 LIKE 回落。
has_table / 已有列 / 已有索引守卫：0001 按当时 ORM 元数据建表，新库跑到
本级时 products 已在，重复 ADD COLUMN / CREATE INDEX 会炸。

C2 的 slug 迁移是 0093；本文件 down_revision 钉在 0093，即使 0093 尚未
出现在本 worktree（并行落地）。

Revision ID: 0094
Revises: 0093
Create Date: 2026-08-14
"""
from typing import Sequence, Union

revision: str = "0094"
down_revision: Union[str, None] = "0093"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

from integration.commerce.catalog_search_schema import apply_upgrade, apply_downgrade

def upgrade() -> None:
    from alembic import op
    apply_upgrade(op.get_bind())


def downgrade() -> None:
    from alembic import op
    apply_downgrade(op.get_bind())
