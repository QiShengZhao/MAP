"""Purchasable product/SKU links for Catalog journal content."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect


revision = "0195"
down_revision = "0194"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if "shop_blog_product_links" in inspect(bind).get_table_names():
        return
    op.create_table(
        "shop_blog_product_links",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("post_id", sa.String(36), sa.ForeignKey("shop_blog_posts.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("merchant_tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("product_id", sa.String(36), nullable=False, index=True),
        sa.Column("variant_id", sa.String(36), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("post_id", "product_id", "variant_id", name="uq_shop_blog_product_link"),
    )
    op.create_index("ix_shop_blog_product_links_post", "shop_blog_product_links", ["tenant_id", "post_id"])
    op.create_index("ix_shop_blog_product_links_product", "shop_blog_product_links", ["merchant_tenant_id", "product_id"])


def downgrade():
    # This is editorial association history.  Roll back application images;
    # do not silently discard live content merchandising records.
    raise RuntimeError("content product links are additive; roll back application images only")
