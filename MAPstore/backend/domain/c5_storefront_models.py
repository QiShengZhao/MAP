"""二期批次 C · C5 店铺装修扩展：页面模块版本（A/B 实验载体）。"""
from datetime import datetime

from sqlalchemy import (Boolean, DateTime, Integer, JSON, String,
                        UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column

from app.infra.db_base import Base, now, uid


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
