"""Catalog-owned purchasable-content links.

The article stays a Catalog-owned editorial record.  Each row here is an
explicit, validated reference to one merchant product and, optionally, one
exact SKU.  Buyer-facing product data is deliberately not copied here: the
public endpoint resolves current seller eligibility, price and inventory for
every request.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from thor_platform.db_base import Base, now, uid


class ShopBlogProductLink(Base):
    __tablename__ = "shop_blog_product_links"
    __table_args__ = (
        UniqueConstraint("post_id", "product_id", "variant_id",
                         name="uq_shop_blog_product_link"),
        Index("ix_shop_blog_product_links_post", "tenant_id", "post_id"),
        Index("ix_shop_blog_product_links_product", "merchant_tenant_id",
              "product_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    # Editorial owner.  This is intentionally distinct from the merchant
    # owner, so a platform guide can safely reference approved merchant goods.
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    post_id: Mapped[str] = mapped_column(ForeignKey("shop_blog_posts.id",
                                                     ondelete="CASCADE"),
                                          index=True)
    merchant_tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    product_id: Mapped[str] = mapped_column(String(36), index=True)
    # Empty means the article recommends the product generally; a non-empty
    # ID must identify an active variant owned by this exact product.
    variant_id: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
