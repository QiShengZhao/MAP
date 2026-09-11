"""shop ERP 商品图册表（erp_product_images）：多图管理 + 主图 + 排序。

图片本体存 MinIO（object_storage），本表只存对象键与回源 URL。
建表后在 postgresql 下执行 RLS_SQL（幂等）自动补齐租户隔离策略。

Revision ID: 0036
Revises: 0035
Create Date: 2026-08-08
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect, text

from thor_platform.db import RLS_SQL

revision: str = "0036"
down_revision: Union[str, None] = "0035"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    # 0001 的 create_all 在模型已注册时会把 erp_product_images 一并建出，
    # 幂等保护：表已存在则跳过
    if "erp_product_images" not in set(inspect(bind).get_table_names()):
        op.create_table(
        "erp_product_images",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("product_id", sa.String(36), nullable=False, index=True),
        sa.Column("image_key", sa.String(512), nullable=False, server_default=""),
        sa.Column("url", sa.String(512), nullable=False, server_default=""),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("is_primary", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Index("ix_erp_product_images_tenant_product",
                 "tenant_id", "product_id", "sort_order"),
    )
    if bind.dialect.name == "postgresql":
        op.execute(text(RLS_SQL))


def downgrade() -> None:
    op.drop_table("erp_product_images")
