"""店铺内容与营销：博客 / 订阅 / 推荐 / 心愿单 + 商品划线价与标签。

买家前台（React storefront）依赖的最后一批数据：
- products.compare_at_price_cents：划线价，> 售价即进入 on_sale 合集
- products.tags：运营标签，/v1/shop/collections/{handle} 按标签取货
- shop_blog_posts / shop_newsletter_subscribers / shop_referrals /
  shop_wishlist_items：品牌志、订阅名单、推荐有礼、服务端心愿单

建表后统一重跑 RLS_SQL（幂等）补租户隔离策略——新增的四张表都带
tenant_id，漏补会被 CI 的 check_rls.py 拦下。

Revision ID: 0077
Revises: 0076
Create Date: 2026-08-10
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect, text

from thor_platform.db import RLS_SQL

revision: str = "0077"
down_revision: Union[str, None] = "0076"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(bind, table: str) -> bool:
    return inspect(bind).has_table(table)


def _has_column(bind, table: str, column: str) -> bool:
    return column in {c["name"] for c in inspect(bind).get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()

    # ---- 商品：划线价 + 运营标签 ----
    if not _has_column(bind, "products", "compare_at_price_cents"):
        op.add_column("products", sa.Column(
            "compare_at_price_cents", sa.Integer(),
            nullable=False, server_default="0"))
    if not _has_column(bind, "products", "tags"):
        op.add_column("products", sa.Column("tags", sa.JSON(), nullable=True))

    # ---- 品牌志 / 博客 ----
    if not _has_table(bind, "shop_blog_posts"):
        op.create_table(
            "shop_blog_posts",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("slug", sa.String(128), nullable=False),
            sa.Column("title", sa.String(255), nullable=False),
            sa.Column("excerpt", sa.Text(), nullable=False, server_default=""),
            sa.Column("body", sa.Text(), nullable=False, server_default=""),
            sa.Column("cover_url", sa.String(512), nullable=False,
                      server_default=""),
            sa.Column("author", sa.String(64), nullable=False,
                      server_default=""),
            sa.Column("tag", sa.String(64), nullable=False, server_default=""),
            sa.Column("titles", sa.JSON(), nullable=True),
            sa.Column("excerpts", sa.JSON(), nullable=True),
            sa.Column("bodies", sa.JSON(), nullable=True),
            sa.Column("status", sa.String(16), nullable=False,
                      server_default="draft"),
            sa.Column("published_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("tenant_id", "slug",
                                name="uq_shop_blog_posts_tenant_slug"),
        )
        op.create_index("ix_shop_blog_posts_tenant_id", "shop_blog_posts",
                        ["tenant_id"])
        op.create_index("ix_shop_blog_posts_tag", "shop_blog_posts", ["tag"])
        op.create_index("ix_shop_blog_posts_status", "shop_blog_posts",
                        ["status"])
        op.create_index("ix_shop_blog_posts_tenant_pub", "shop_blog_posts",
                        ["tenant_id", "published_at"])

    # ---- 邮件订阅 ----
    if not _has_table(bind, "shop_newsletter_subscribers"):
        op.create_table(
            "shop_newsletter_subscribers",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("email", sa.String(255), nullable=False),
            sa.Column("lang", sa.String(16), nullable=False, server_default=""),
            sa.Column("source", sa.String(32), nullable=False,
                      server_default="shopfront"),
            sa.Column("status", sa.String(16), nullable=False,
                      server_default="subscribed"),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("tenant_id", "email",
                                name="uq_shop_newsletter_tenant_email"),
        )
        op.create_index("ix_shop_newsletter_subscribers_tenant_id",
                        "shop_newsletter_subscribers", ["tenant_id"])
        op.create_index("ix_shop_newsletter_subscribers_status",
                        "shop_newsletter_subscribers", ["status"])

    # ---- 推荐有礼 ----
    if not _has_table(bind, "shop_referrals"):
        op.create_table(
            "shop_referrals",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("email", sa.String(255), nullable=False),
            sa.Column("friend_email", sa.String(255), nullable=False),
            sa.Column("code", sa.String(32), nullable=False),
            sa.Column("status", sa.String(16), nullable=False,
                      server_default="invited"),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("tenant_id", "email", "friend_email",
                                name="uq_shop_referrals_pair"),
        )
        op.create_index("ix_shop_referrals_tenant_id", "shop_referrals",
                        ["tenant_id"])
        op.create_index("ix_shop_referrals_code", "shop_referrals", ["code"])
        op.create_index("ix_shop_referrals_status", "shop_referrals",
                        ["status"])
        op.create_index("ix_shop_referrals_tenant_email", "shop_referrals",
                        ["tenant_id", "email"])

    # ---- 心愿单（登录用户） ----
    if not _has_table(bind, "shop_wishlist_items"):
        op.create_table(
            "shop_wishlist_items",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("user_id", sa.String(36), nullable=False),
            sa.Column("product_id", sa.String(36), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("tenant_id", "user_id", "product_id",
                                name="uq_shop_wishlist_tenant_user_product"),
        )
        op.create_index("ix_shop_wishlist_items_tenant_id",
                        "shop_wishlist_items", ["tenant_id"])
        op.create_index("ix_shop_wishlist_items_user_id",
                        "shop_wishlist_items", ["user_id"])
        op.create_index("ix_shop_wishlist_items_product_id",
                        "shop_wishlist_items", ["product_id"])

    # 新表补租户 RLS（幂等，与 0027 / 0076 同一套路）
    if bind.dialect.name == "postgresql":
        op.execute(text(RLS_SQL))


def downgrade() -> None:
    bind = op.get_bind()
    for t in ("shop_wishlist_items", "shop_referrals",
              "shop_newsletter_subscribers", "shop_blog_posts"):
        if _has_table(bind, t):
            op.drop_table(t)
    if _has_column(bind, "products", "tags"):
        op.drop_column("products", "tags")
    if _has_column(bind, "products", "compare_at_price_cents"):
        op.drop_column("products", "compare_at_price_cents")
