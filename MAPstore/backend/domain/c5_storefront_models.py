"""二期批次 C · C5 店铺装修扩展：页面模块版本（A/B 实验载体）。"""
from datetime import datetime

from sqlalchemy import (Boolean, DateTime, Index, Integer, JSON, String,
                        UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column

from MAPstore.core.db_base import Base, now, uid


class ErpWebsitePageVariant(Base):
    """同一 CMS 页面 slug 下的已发布版本。modules 是模块 JSON 列表。"""
    __tablename__ = "erp_website_page_variants"
    __table_args__ = (
        UniqueConstraint("tenant_id", "page_id", "variant_id",
                         name="uq_erp_website_page_variants_page_variant"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    page_id: Mapped[str] = mapped_column(String(36), index=True)
    variant_id: Mapped[str] = mapped_column(String(64))
    label: Mapped[str] = mapped_column(String(128), default="")
    modules: Mapped[list] = mapped_column(JSON, default=list)
    traffic_pct: Mapped[int] = mapped_column(Integer, default=100)
    published: Mapped[bool] = mapped_column(Boolean, default=False)
    starts_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    ends_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ErpStorefrontPageDraft(Base):
    """The single mutable editor snapshot for one tenant-owned website page."""
    __tablename__ = "erp_storefront_page_drafts"
    __table_args__ = (UniqueConstraint("tenant_id", "page_id",
                                       name="uq_erp_storefront_draft_page"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    page_id: Mapped[str] = mapped_column(String(36), index=True)
    revision: Mapped[int] = mapped_column(Integer, default=0)
    schema_version: Mapped[int] = mapped_column(Integer, default=1)
    template: Mapped[str] = mapped_column(String(64), default="product_grid")
    modules: Mapped[list] = mapped_column(JSON, default=list)
    updated_by: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ErpStorefrontPageRelease(Base):
    """Immutable renderable page snapshot.  Public reads use only these rows."""
    __tablename__ = "erp_storefront_page_releases"
    __table_args__ = (
        UniqueConstraint("tenant_id", "page_id", "release_revision",
                         name="uq_erp_storefront_release_page_revision"),
        Index("ix_erp_storefront_release_tenant_page", "tenant_id", "page_id"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    page_id: Mapped[str] = mapped_column(String(36), index=True)
    release_revision: Mapped[int] = mapped_column(Integer)
    source_draft_revision: Mapped[int] = mapped_column(Integer, default=0)
    source_release_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    schema_version: Mapped[int] = mapped_column(Integer, default=1)
    template: Mapped[str] = mapped_column(String(64), default="product_grid")
    modules: Mapped[list] = mapped_column(JSON, default=list)
    kind: Mapped[str] = mapped_column(String(24), default="publish")
    published_by: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class ErpStorefrontPublicationSchedule(Base):
    """A conditional future pointer switch to one immutable release."""
    __tablename__ = "erp_storefront_publication_schedules"
    __table_args__ = (
        UniqueConstraint("operation_key", name="uq_erp_storefront_schedule_operation_key"),
        Index("ix_erp_storefront_schedule_due", "status", "publish_at"),
        Index("ix_erp_storefront_schedule_tenant_page", "tenant_id", "page_id"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    page_id: Mapped[str] = mapped_column(String(36), index=True)
    release_revision: Mapped[int] = mapped_column(Integer)
    expected_published_revision: Mapped[int] = mapped_column(Integer, default=0)
    publish_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    # New service-created rows provide a canonical hash. The legacy fallback
    # keeps direct historical imports insertable while migration backfills old
    # rows without guessing their semantic identity.
    operation_key: Mapped[str] = mapped_column(
        String(64), nullable=False, default=lambda: "legacy:" + uid())
    status: Mapped[str] = mapped_column(String(24), default="scheduled", index=True)
    created_by: Mapped[str] = mapped_column(String(36), default="")
    executed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    conflict_reason: Mapped[str] = mapped_column(String(255), default="")
    parent_schedule_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    cancelled_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class ErpStorefrontPreview(Base):
    """Revocable, expiring, read-only snapshot preview; raw tokens are never stored."""
    __tablename__ = "erp_storefront_previews"
    __table_args__ = (UniqueConstraint("token_hash", name="uq_erp_storefront_preview_token"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    page_id: Mapped[str] = mapped_column(String(36), index=True)
    source_revision: Mapped[int] = mapped_column(Integer, default=0)
    schema_version: Mapped[int] = mapped_column(Integer, default=1)
    template: Mapped[str] = mapped_column(String(64), default="product_grid")
    modules: Mapped[list] = mapped_column(JSON, default=list)
    token_hash: Mapped[str] = mapped_column(String(64), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_by: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
