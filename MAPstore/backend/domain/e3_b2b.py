"""二期批次 E · E3 B2B 批发：阶梯价 / 报价单 / 报价行。"""
from datetime import datetime

from sqlalchemy import (Boolean, DateTime, Integer, String, Text,
                        UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column

from MAPstore.core.db_base import Base, now, uid


class B2bPriceTier(Base):
    """阶梯价：同一商品按数量门槛给不同单价。"""
    __tablename__ = "b2b_price_tiers"
    __table_args__ = (
        UniqueConstraint("tenant_id", "product_id", "min_qty",
                         name="uq_b2b_price_tiers_tenant_product_min"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    product_id: Mapped[str] = mapped_column(String(36), index=True)
    variant_id: Mapped[str] = mapped_column(String(36), default="")
    name: Mapped[str] = mapped_column(String(64), default="")
    min_qty: Mapped[int] = mapped_column(Integer, default=1)
    unit_price_cents: Mapped[int] = mapped_column(Integer, default=0)
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class B2bQuoteRequest(Base):
    """B2B 报价单：状态机 draft / submitted / approved / rejected / cancelled。"""
    __tablename__ = "b2b_quote_requests"
    __table_args__ = (
        UniqueConstraint("tenant_id", "quote_no",
                         name="uq_b2b_quote_requests_tenant_no"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    contact_id: Mapped[str] = mapped_column(String(36), index=True)
    quote_no: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16), default="draft",
                                        index=True)
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    subtotal_cents: Mapped[int] = mapped_column(Integer, default=0)
    discount_cents: Mapped[int] = mapped_column(Integer, default=0)
    tax_cents: Mapped[int] = mapped_column(Integer, default=0)
    total_cents: Mapped[int] = mapped_column(Integer, default=0)
    credit_terms_days: Mapped[int] = mapped_column(Integer, default=0)
    moq: Mapped[int] = mapped_column(Integer, default=1)
    notes: Mapped[str] = mapped_column(Text, default="")
    requested_by: Mapped[str] = mapped_column(String(36), default="")
    approved_by: Mapped[str] = mapped_column(String(36), default="")
    approved_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True)
    # Durable ERP-side receipt for the Order handoff.  These fields are only
    # written after Order has acknowledged creation; an empty order_id means
    # the quote has not been handed off successfully yet.
    handoff_idempotency_key: Mapped[str] = mapped_column(
        String(128), default="", index=True)
    handoff_request_hash: Mapped[str] = mapped_column(
        String(64), default="")
    order_id: Mapped[str] = mapped_column(
        String(36), default="", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class B2bQuoteLine(Base):
    """报价行：成交时按这里锁定的单价结算，不再回读阶梯价。"""
    __tablename__ = "b2b_quote_lines"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    quote_id: Mapped[str] = mapped_column(String(36), index=True)
    product_id: Mapped[str] = mapped_column(String(36), index=True)
    variant_id: Mapped[str] = mapped_column(String(36), default="")
    qty: Mapped[int] = mapped_column(Integer, default=1)
    unit_price_cents: Mapped[int] = mapped_column(Integer, default=0)
    line_total_cents: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
