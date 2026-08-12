"""add multilingual names to shop_categories and seller_shops.

0001 用 Base.metadata.create_all 建当前模型全部表（ShopCategory.names 已在
模型中），全新库跑到本迁移时 shop_categories.names 往往已存在，必须做
存在性判断；seller_shops.names 供 Task 7 使用，模型尚未加列。

Revision ID: 0078
Revises: 0077
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0078"
down_revision: Union[str, None] = "0077"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_column(bind, table: str, column: str) -> bool:
    return column in {c["name"] for c in inspect(bind).get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_column(bind, "shop_categories", "names"):
        op.add_column("shop_categories", sa.Column(
            "names", sa.JSON(), nullable=True))
    if not _has_column(bind, "seller_shops", "names"):
        op.add_column("seller_shops", sa.Column(
            "names", sa.JSON(), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    if _has_column(bind, "seller_shops", "names"):
        op.drop_column("seller_shops", "names")
    if _has_column(bind, "shop_categories", "names"):
        op.drop_column("shop_categories", "names")
