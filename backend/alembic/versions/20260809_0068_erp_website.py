"""网站管理模块：站点配置 / CMS 页面 / 多语言内容 / 渠道店铺。

Revision ID: 0068
Revises: 0067_workflows
Create Date: 2026-08-09
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect


revision: str = "0068"
down_revision: Union[str, None] = "0067"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(bind, name: str) -> bool:
    return name in inspect(bind).get_table_names()


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind, "erp_website_sites"):
        op.create_table(
            "erp_website_sites",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False,
                      index=True),
            sa.Column("code", sa.String(32), nullable=False,
                      server_default=""),
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("domain", sa.String(255), nullable=False,
                      server_default=""),
            sa.Column("status", sa.String(24), nullable=False,
                      server_default="draft", index=True),
            sa.Column("is_default", sa.Boolean(), nullable=False,
                      server_default="0"),
            sa.Column("default_locale", sa.String(16), nullable=False,
                      server_default="en"),
            sa.Column("locales", sa.JSON(), nullable=False,
                      server_default="[]"),
            sa.Column("currencies", sa.JSON(), nullable=False,
                      server_default="[]"),
            sa.Column("timezone", sa.String(64), nullable=False,
                      server_default="UTC"),
            sa.Column("seo_title", sa.String(255), nullable=False,
                      server_default=""),
            sa.Column("seo_description", sa.Text(), nullable=False,
                      server_default=""),
            sa.Column("seo_keywords", sa.String(255), nullable=False,
                      server_default=""),
            sa.Column("logo_url", sa.String(512), nullable=False,
                      server_default=""),
            sa.Column("favicon_url", sa.String(512), nullable=False,
                      server_default=""),
            sa.Column("footer_text", sa.Text(), nullable=False,
                      server_default=""),
            sa.Column("nav_menus", sa.JSON(), nullable=False,
                      server_default="{}"),
            sa.Column("banners", sa.JSON(), nullable=False,
                      server_default="[]"),
            sa.Column("note", sa.Text(), nullable=False,
                      server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("tenant_id", "code",
                                name="uq_erp_website_sites_tenant_code"),
        )
    if not _has_table(bind, "erp_website_pages"):
        op.create_table(
            "erp_website_pages",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False,
                      index=True),
            sa.Column("site_id", sa.String(36), nullable=False,
                      index=True),
            sa.Column("slug", sa.String(128), nullable=False,
                      server_default=""),
            sa.Column("title", sa.String(255), nullable=False),
            sa.Column("page_type", sa.String(24), nullable=False,
                      server_default="custom"),
            sa.Column("content", sa.Text(), nullable=False,
                      server_default=""),
            sa.Column("status", sa.String(24), nullable=False,
                      server_default="draft", index=True),
            sa.Column("sort_order", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("seo_title", sa.String(255), nullable=False,
                      server_default=""),
            sa.Column("seo_description", sa.Text(), nullable=False,
                      server_default=""),
            sa.Column("published_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("tenant_id", "site_id", "slug",
                                name="uq_erp_website_pages_site_slug"),
        )
    if not _has_table(bind, "erp_website_i18n"):
        op.create_table(
            "erp_website_i18n",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False,
                      index=True),
            sa.Column("site_id", sa.String(36), nullable=False,
                      index=True),
            sa.Column("ref_type", sa.String(16), nullable=False,
                      server_default="site"),
            sa.Column("ref_id", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("field", sa.String(32), nullable=False,
                      server_default="title"),
            sa.Column("locale", sa.String(16), nullable=False,
                      server_default="en"),
            sa.Column("value", sa.Text(), nullable=False,
                      server_default=""),
            sa.Column("translated", sa.Boolean(), nullable=False,
                      server_default="0"),
            sa.Column("auto_translated", sa.Boolean(), nullable=False,
                      server_default="0"),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("tenant_id", "site_id", "ref_type",
                                "ref_id", "locale", "field",
                                name="uq_erp_website_i18n_ref_locale"),
        )
    if not _has_table(bind, "erp_channel_stores"):
        op.create_table(
            "erp_channel_stores",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False,
                      index=True),
            sa.Column("channel", sa.String(32), nullable=False,
                      index=True),
            sa.Column("store_code", sa.String(64), nullable=False,
                      server_default=""),
            sa.Column("store_name", sa.String(128), nullable=False),
            sa.Column("region", sa.String(32), nullable=False,
                      server_default=""),
            sa.Column("currency", sa.String(8), nullable=False,
                      server_default="USD"),
            sa.Column("status", sa.String(24), nullable=False,
                      server_default="active", index=True),
            sa.Column("auth_status", sa.String(24), nullable=False,
                      server_default="not_authorized"),
            sa.Column("external_shop_id", sa.String(128), nullable=False,
                      server_default=""),
            sa.Column("website_site_id", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("last_sync_at", sa.DateTime(), nullable=True),
            sa.Column("last_error", sa.Text(), nullable=False,
                      server_default=""),
            sa.Column("note", sa.Text(), nullable=False,
                      server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("tenant_id", "channel", "store_code",
                                name="uq_erp_channel_stores_tenant_store"),
        )


def downgrade() -> None:
    if op.get_bind().dialect.name == "sqlite":
        return
    bind = op.get_bind()
    for table in ("erp_channel_stores", "erp_website_i18n",
                  "erp_website_pages", "erp_website_sites"):
        if _has_table(bind, table):
            op.drop_table(table)
