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

from sqlalchemy import inspect, text

revision: str = "0094"
down_revision: Union[str, None] = "0093"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = "products"
_COL = "search_vector"
_IDX_NAME = "ix_products_name_trgm"
_IDX_DESC = "ix_products_description_trgm"
_IDX_VEC = "ix_products_search_vector"

_SEARCH_VECTOR_SQL = """
ALTER TABLE products ADD COLUMN search_vector tsvector
GENERATED ALWAYS AS (
  to_tsvector(
    'simple'::regconfig,
    coalesce(name, '') || ' ' ||
    coalesce(description, '') || ' ' ||
    coalesce(tags::text, '')
  )
) STORED
"""


def apply_upgrade(bind) -> None:
    """Idempotent; no-op on non-PostgreSQL (SQLite tests)."""
    if bind.dialect.name != "postgresql":
        return
    insp = inspect(bind)
    if not insp.has_table(_TABLE):
        return
    bind.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
    indexes = {i["name"] for i in insp.get_indexes(_TABLE)}
    if _IDX_NAME not in indexes:
        bind.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_products_name_trgm "
            "ON products USING gin (name gin_trgm_ops)"
        ))
    if _IDX_DESC not in indexes:
        bind.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_products_description_trgm "
            "ON products USING gin (description gin_trgm_ops)"
        ))
    cols = {c["name"] for c in insp.get_columns(_TABLE)}
    if _COL not in cols:
        bind.execute(text(_SEARCH_VECTOR_SQL))
    indexes = {i["name"] for i in inspect(bind).get_indexes(_TABLE)}
    if _IDX_VEC not in indexes:
        bind.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_products_search_vector "
            "ON products USING gin (search_vector)"
        ))


def apply_downgrade(bind) -> None:
    if bind.dialect.name != "postgresql":
        return
    insp = inspect(bind)
    if not insp.has_table(_TABLE):
        return
    indexes = {i["name"] for i in insp.get_indexes(_TABLE)}
    for name in (_IDX_VEC, _IDX_NAME, _IDX_DESC):
        if name in indexes:
            bind.execute(text(f"DROP INDEX IF EXISTS {name}"))
    cols = {c["name"] for c in inspect(bind).get_columns(_TABLE)}
    if _COL in cols:
        bind.execute(text("ALTER TABLE products DROP COLUMN search_vector"))


def upgrade() -> None:
    from alembic import op
    apply_upgrade(op.get_bind())


def downgrade() -> None:
    from alembic import op
    apply_downgrade(op.get_bind())
