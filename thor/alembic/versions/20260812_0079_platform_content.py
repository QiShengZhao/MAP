"""add platform_contents table.

0001 用 Base.metadata.create_all 建当前模型全部表（PlatformContent 已在
模型中），全新库跑到本迁移时 platform_contents 往往已存在，必须做
存在性判断。

Revision ID: 0079
Revises: 0078
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0079"
down_revision: Union[str, None] = "0078"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_column(table: str, column: str) -> bool:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if table not in insp.get_table_names():
        return False
    return column in [c["name"] for c in insp.get_columns(table)]


def upgrade() -> None:
    if _has_column("platform_contents", "id"):
        return
    op.create_table(
        "platform_contents",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("content_type", sa.String(24), nullable=False, index=True),
        sa.Column("handle", sa.String(128), nullable=False, default=""),
        sa.Column("titles", sa.JSON(), nullable=True),
        sa.Column("bodies", sa.JSON(), nullable=True),
        sa.Column("image_url", sa.String(512), nullable=False, default=""),
        sa.Column("link_url", sa.String(512), nullable=False, default=""),
        sa.Column("sort_order", sa.Integer(), nullable=False, default=0),
        sa.Column("active", sa.Boolean(), nullable=False, default=True),
        sa.Column("start_at", sa.DateTime(), nullable=True),
        sa.Column("end_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("platform_contents")
