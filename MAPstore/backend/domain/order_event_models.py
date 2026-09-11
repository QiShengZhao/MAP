"""Durable domain-event outbox owned by the ORDER database.

This module deliberately contains no ERP/CATALOG imports.  The order service
records the event in the same transaction as the order mutation; the order
outbox worker publishes the value DTO to the shared event bus afterwards.
"""
from datetime import datetime

from sqlalchemy import DateTime, Index, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from thor_platform.db_base import Base, now, uid


class OrderDomainEvent(Base):
    """ORDER-owned transactional outbox row for order domain facts."""

    __tablename__ = "order_domain_events"
    __table_args__ = (
        UniqueConstraint("tenant_id", "idempotency_key",
                         name="uq_order_domain_events_tenant_key"),
        Index("ix_order_domain_events_pending", "status", "available_at",
              "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    event_type: Mapped[str] = mapped_column(String(96), index=True)
    aggregate_type: Mapped[str] = mapped_column(String(64), default="order")
    aggregate_id: Mapped[str] = mapped_column(String(64), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(255))
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    trace_id: Mapped[str] = mapped_column(String(64), default="")
    status: Mapped[str] = mapped_column(String(24), default="pending", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=12)
    available_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                     index=True)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                           nullable=True)
    last_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                  index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                  onupdate=now)
