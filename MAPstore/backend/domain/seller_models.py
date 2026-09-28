"""Catalog-owned merchant storefront authority, without Thor foreign keys."""
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, Integer, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from MAPstore.core.db_base import Base, now, uid


class SellerShop(Base):
    __tablename__ = "seller_shops"
    __table_args__ = (
        CheckConstraint("status IN ('apply','approved','active','rejected','suspended')",
                        name="ck_seller_shops_status"),
        CheckConstraint("commission_rate_bps BETWEEN 0 AND 10000",
                        name="ck_seller_shops_commission"),
        CheckConstraint("commerce_kind IN ('merchant','self_operated')",
                        name="ck_seller_shops_kind"),
        CheckConstraint("commerce_kind <> 'self_operated' OR commission_rate_bps = 0",
                        name="ck_seller_shops_self_commission"),
        CheckConstraint("version > 0", name="ck_seller_shops_version"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), unique=True, index=True)
    store_name: Mapped[str] = mapped_column(String(128))
    store_slug: Mapped[str] = mapped_column(String(64), unique=True)
    store_logo: Mapped[str] = mapped_column(String(512), default="")
    names: Mapped[dict] = mapped_column(JSON, default=dict)
    description: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(24), default="apply", index=True)
    commission_rate_bps: Mapped[int] = mapped_column(Integer, default=0)
    contact_email: Mapped[str] = mapped_column(String(255), default="")
    commerce_kind: Mapped[str] = mapped_column(String(24), default="merchant",
                                               server_default="merchant")
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class SellerShopEvent(Base):
    """Authoritative append-only record committed with every shop mutation."""
    __tablename__ = "seller_shop_events"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    shop_id: Mapped[str] = mapped_column(String(36), index=True)
    actor_id: Mapped[str] = mapped_column(String(128))
    actor_kind: Mapped[str] = mapped_column(String(24), default="user")
    action: Mapped[str] = mapped_column(String(64))
    before: Mapped[dict] = mapped_column(JSON, default=dict)
    after: Mapped[dict] = mapped_column(JSON, default=dict)
    request_id: Mapped[str] = mapped_column(String(128), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
