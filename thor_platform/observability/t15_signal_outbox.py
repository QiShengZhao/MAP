"""ERP-owned durable receipt/outbox for T15 exception signals.

The table is declared in the shared observability package so Catalog and Order
can write the owner-owned contract without importing ERP business models.
"""
from datetime import datetime

from sqlalchemy import DateTime, Index, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from thor_platform.db_base import Base, now, uid


class T15SignalOutbox(Base):
    """One durable receipt and pending dispatch row per stable signal event."""

    __tablename__ = "erp_t15_signal_outbox"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "signal_kind", "event_digest",
            name="uq_erp_t15_signal_outbox_event_digest",
        ),
        Index(
            "ix_erp_t15_signal_outbox_dispatch",
            "dispatch_state", "available_at", "created_at",
        ),
        Index(
            "ix_erp_t15_signal_outbox_tenant_created",
            "tenant_id", "created_at",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    signal_kind: Mapped[str] = mapped_column(String(64))
    operation: Mapped[str] = mapped_column(String(64), index=True)
    # Restricted display/debug value; never use it as a uniqueness boundary.
    event_key: Mapped[str] = mapped_column(String(255))
    event_digest: Mapped[str] = mapped_column(String(64), index=True)
    error_code: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    request_id: Mapped[str] = mapped_column(String(128), default="")
    correlation_id: Mapped[str] = mapped_column(String(128), default="")
    dispatch_state: Mapped[str] = mapped_column(
        String(24), default="pending", index=True,
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    available_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=now, onupdate=now,
    )
