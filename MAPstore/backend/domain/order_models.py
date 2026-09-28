"""Order-domain durable outbox models."""
from datetime import datetime

from sqlalchemy import DateTime, Index, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from MAPstore.core.db_base import Base, now, uid


class OrderErpStockOutbox(Base):
    """Reliable ORDER-owned handoff for ERP inventory reservations/releases."""
    __tablename__ = "order_erp_stock_outbox"
    __table_args__ = (
        UniqueConstraint("tenant_id", "order_id", "operation_key",
                         "product_id", "variant_id", "mtype",
                         name="uq_order_erp_stock_outbox_line"),
        Index("ix_order_erp_stock_outbox_pending", "status", "available_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    order_id: Mapped[str] = mapped_column(String(64), index=True)
    operation_key: Mapped[str] = mapped_column(String(96), default="default")
    product_id: Mapped[str] = mapped_column(String(36))
    variant_id: Mapped[str] = mapped_column(String(36), default="")
    qty: Mapped[int] = mapped_column(Integer)
    mtype: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str] = mapped_column(String(128), default="")
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    available_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    last_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class CheckoutSaga(Base):
    """Durable coordinator for the split checkout reservation workflow.

    The row is committed before Catalog or the payment provider is called. It
    therefore survives an Order transaction rollback or process crash and
    gives maintenance enough facts to replay the idempotent reservation,
    expire/refund an orphan checkout, and release stock deterministically.
    """
    __tablename__ = "checkout_sagas"
    __table_args__ = (
        UniqueConstraint("checkout_key", name="uq_checkout_saga_key"),
        Index("ix_checkout_saga_status_available", "status", "available_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    checkout_key: Mapped[str] = mapped_column(String(128), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), default="")
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    order_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    order_no: Mapped[str] = mapped_column(String(32), default="", index=True)
    stock_operation_key: Mapped[str] = mapped_column(String(128), default="")
    stock_lines: Mapped[list] = mapped_column(JSON, default=list)
    payment_provider: Mapped[str] = mapped_column(String(16), default="")
    checkout_payload: Mapped[dict] = mapped_column(JSON, default=dict)
    provider_ref: Mapped[str] = mapped_column(String(128), default="")
    checkout_url: Mapped[str] = mapped_column(String(2048), default="")
    status: Mapped[str] = mapped_column(String(24), default="started", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    available_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                     index=True)
    last_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                  onupdate=now)


class B2bOrderHandoff(Base):
    """Order-owned durable coordinator for an approved B2B quote.

    The row is committed before Catalog is called.  A process crash after a
    reservation therefore reuses the same attempt/key, while a failed local
    Order write can advance to a fresh attempt after compensation.  The ERP
    quote is never allowed to write this table directly.
    """
    __tablename__ = "b2b_order_handoffs"
    __table_args__ = (
        UniqueConstraint("tenant_id", "idempotency_key",
                         name="uq_b2b_order_handoffs_tenant_key"),
        Index("ix_b2b_order_handoffs_status", "status", "updated_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(128))
    request_hash: Mapped[str] = mapped_column(String(64), default="")
    quote_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    contact_id: Mapped[str] = mapped_column(String(36), default="")
    order_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    # The composite status/updated_at index below is the sole status index.
    status: Mapped[str] = mapped_column(String(24), default="reserving")
    stock_lines: Mapped[list] = mapped_column(JSON, default=list)
    last_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                  onupdate=now)


class SubscriptionOrderHandoff(Base):
    """ORDER-owned durable coordinator for subscription invoice creation."""
    __tablename__ = "subscription_order_handoffs"
    __table_args__ = (
        UniqueConstraint("tenant_id", "idempotency_key",
                         name="uq_subscription_order_handoffs_tenant_key"),
        UniqueConstraint("tenant_id", "subscription_id", "billing_period_key",
                         name="uq_subscription_order_handoffs_period"),
        Index("ix_subscription_order_handoffs_status", "status", "updated_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    subscription_id: Mapped[str] = mapped_column(String(36), index=True)
    billing_period_key: Mapped[str] = mapped_column(String(64))
    idempotency_key: Mapped[str] = mapped_column(String(128))
    request_hash: Mapped[str] = mapped_column(String(64), default="")
    order_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(24), default="reserving")
    stock_lines: Mapped[list] = mapped_column(JSON, default=list)
    last_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                  onupdate=now)
