"""ERP-owned fulfillment saga state.

The ERP database is the durable coordinator for the two-owner fulfillment
workflow.  Order shipment facts remain Order-owned; this table only stores the
intent and the progress markers needed to safely retry each remote step.
"""
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Index, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.infra.db_base import Base, now, uid


class ErpFulfillmentSaga(Base):
    """Durable ERP -> Order shipment workflow.

    ``stock_applied`` and ``order_shipment_applied`` are monotonic markers.
    They are committed separately so a crash between the two service calls is
    recovered without repeating a stock movement or creating a second
    shipment (the Order RPC is tracking-number idempotent).
    """

    __tablename__ = "erp_fulfillment_sagas"
    __table_args__ = (
        UniqueConstraint("tenant_id", "batch_id", "order_id",
                         name="uq_erp_fulfillment_saga_order"),
        Index("ix_erp_fulfillment_saga_pending", "status", "available_at"),
        Index("ix_erp_fulfillment_saga_batch", "tenant_id", "batch_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    batch_id: Mapped[str] = mapped_column(String(36), index=True)
    order_id: Mapped[str] = mapped_column(String(64), index=True)
    operation_key: Mapped[str] = mapped_column(String(128), unique=True)
    warehouse_id: Mapped[str] = mapped_column(String(36), default="")
    carrier: Mapped[str] = mapped_column(String(64), default="")
    tracking_no: Mapped[str] = mapped_column(String(128), default="")
    items: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(24), default="pending", index=True)
    stock_applied: Mapped[bool] = mapped_column(Boolean, default=False)
    order_shipment_applied: Mapped[bool] = mapped_column(Boolean, default=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    available_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                     index=True)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                  onupdate=now)
