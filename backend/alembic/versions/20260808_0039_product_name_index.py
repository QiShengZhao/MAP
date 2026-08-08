"""商品 name 字段加索引（tenant_id, name），缓解列表全表 ILIKE 扫描与排序。

注：前导通配符 ILIKE '%kw%' 仍需 trigram（pg_trgm）才能真正走索引；
本迁移先加 Btree 索引覆盖等值/前缀查询与排序，跨 PG/SQLite 可移植。

Revision ID: 0039
Revises: 0038
Create Date: 2026-08-08
"""
from typing import Sequence, Union

from alembic import op
from sqlalchemy import inspect

revision: str = "0039"
down_revision: Union[str, None] = "0038"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

INDEX_NAME = "ix_products_tenant_name"


def upgrade() -> None:
    bind = op.get_bind()
    existing = {i["name"] for i in inspect(bind).get_indexes("products")}
    if INDEX_NAME not in existing:
        op.create_index(INDEX_NAME, "products", ["tenant_id", "name"], unique=False)


def downgrade() -> None:
    bind = op.get_bind()
    existing = {i["name"] for i in inspect(bind).get_indexes("products")}
    if INDEX_NAME in existing:
        op.drop_index(INDEX_NAME, table_name="products")
