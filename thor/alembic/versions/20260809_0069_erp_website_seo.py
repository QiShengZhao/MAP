"""网站管理 · SEO 运营配置（核心关键词 / robots / 结构化数据）。

Revision ID: 0069
Revises: 0068_erp_website
Create Date: 2026-08-09
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect


revision: str = "0069"
down_revision: Union[str, None] = "0068"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(bind, name: str) -> bool:
    return name in inspect(bind).get_table_names()


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind, "erp_website_seo"):
        op.create_table(
            "erp_website_seo",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False,
                      index=True),
            sa.Column("site_id", sa.String(36), nullable=False,
                      index=True),
            sa.Column("primary_keywords", sa.JSON(), nullable=False,
                      server_default="[]"),
            sa.Column("meta_robots", sa.String(64), nullable=False,
                      server_default="index,follow"),
            sa.Column("schema_types", sa.JSON(), nullable=False,
                      server_default="[]"),
            sa.Column("robots_rules", sa.JSON(), nullable=False,
                      server_default="[]"),
            sa.Column("brand_name", sa.String(128), nullable=False,
                      server_default=""),
            sa.Column("social_links", sa.JSON(), nullable=False,
                      server_default="[]"),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("tenant_id", "site_id",
                                name="uq_erp_website_seo_tenant_site"),
        )


def downgrade() -> None:
    if op.get_bind().dialect.name == "sqlite":
        return
    bind = op.get_bind()
    if _has_table(bind, "erp_website_seo"):
        op.drop_table("erp_website_seo")
