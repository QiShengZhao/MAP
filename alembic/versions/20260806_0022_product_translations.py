"""product content translations (i18n)

Revision ID: 0022
Revises: 0021
Create Date: 2026-08-06

商品内容多语言：在 products 表新增 translations JSON 列，
结构为 {"zh-CN": {"name": ..., "description": ...}, ...}。
缺省语种回落英文主档字段，不强制全覆盖。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0022"
down_revision: Union[str, None] = "0021"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if "translations" not in {c["name"] for c in inspect(bind).get_columns("products")}:
        op.add_column(
            "products",
            sa.Column("translations", sa.JSON(), nullable=False,
                      server_default=sa.text("'{}'")),
        )


def downgrade() -> None:
    bind = op.get_bind()
    if "translations" in {c["name"] for c in inspect(bind).get_columns("products")}:
        op.drop_column("products", "translations")
