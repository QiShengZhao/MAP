"""商家店铺（Shopify 式多商家）：一商家租户一店，平台自营为默认店铺。

Revision ID: 0070
Revises: 0069_erp_website_seo
Create Date: 2026-08-09
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect


revision: str = "0070"
down_revision: Union[str, None] = "0069"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(bind, name: str) -> bool:
    return name in inspect(bind).get_table_names()


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind, "seller_shops"):
        op.create_table(
            "seller_shops",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False,
                      unique=True, index=True),
            sa.Column("store_name", sa.String(128), nullable=False),
            sa.Column("store_slug", sa.String(64), nullable=False,
                      unique=True),
            sa.Column("store_logo", sa.String(512), nullable=False,
                      server_default=""),
            sa.Column("description", sa.Text(), nullable=False,
                      server_default=""),
            sa.Column("status", sa.String(24), nullable=False,
                      server_default="apply", index=True),
            sa.Column("commission_rate_bps", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("contact_email", sa.String(255), nullable=False,
                      server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )


def downgrade() -> None:
    if op.get_bind().dialect.name == "sqlite":
        return
    bind = op.get_bind()
    if _has_table(bind, "seller_shops"):
        op.drop_table("seller_shops")
