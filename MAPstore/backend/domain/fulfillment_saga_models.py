"""ERP-owned fulfillment saga state.

The ERP database is the durable coordinator for the two-owner fulfillment
workflow.  Order shipment facts remain Order-owned; this table only stores the
intent and the progress markers needed to safely retry each remote step.
"""
from datetime import datetime

from sqlalchemy import (Boolean, CheckConstraint, DateTime, Index, Integer,
                        JSON, String, Text, UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column

from thor_platform.db_base import Base, now, uid
from MAPstore.backend.domain.receipt_storage_guards import (
    YUNEXPRESS_BOOKING_RECEIPT_CHECKS,
)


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
    # Order owns the Shipment record.  ERP stores only the remote identifier
    # returned by the authenticated Order RPC so the durable saga can prove
    # which shopper-facing shipment it advanced without importing Order ORM.
    order_shipment_id: Mapped[str] = mapped_column(String(36), default="")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    available_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                     index=True)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                  onupdate=now)


class ErpYunExpressBookingReceipt(Base):
    """Immutable ERP receipt for a provider-issued YunExpress waybill.

    The raw carrier request includes recipient information and must never be
    retained or exposed by ERP.  This receipt instead keeps the deterministic
    SHA-256 of that request, the Order-owned reference, and the provider's
    issued tracking number.  The tenant/saga uniqueness is the idempotency
    authority: a retry may recover the exact same receipt but can never turn
    it into a different shipment, service, or customer order.

    ``order_shipment_id`` deliberately remains on :class:`ErpFulfillmentSaga`.
    Order owns that entity; the receipt links to it through ``saga_id`` while
    retaining only the immutable booking evidence.
    """

    __tablename__ = "erp_yunexpress_booking_receipts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "saga_id",
                         name="uq_erp_yunexpress_receipt_saga"),
        UniqueConstraint("tenant_id", "batch_id", "order_id",
                         name="uq_erp_yunexpress_receipt_batch_order"),
        UniqueConstraint("tenant_id", "tracking_no",
                         name="uq_erp_yunexpress_receipt_tracking"),
        Index("ix_erp_yunexpress_receipt_batch",
              "tenant_id", "batch_id", "created_at"),
        Index("ix_erp_yunexpress_receipt_order",
              "tenant_id", "order_id"),
        CheckConstraint("provider = 'yunexpress'",
                        name="ck_erp_yunexpress_receipt_provider"),
        CheckConstraint("length(trim(service_code)) > 0",
                        name="ck_erp_yunexpress_receipt_service"),
        CheckConstraint("length(trim(customer_order_no)) > 0",
                        name="ck_erp_yunexpress_receipt_customer_order"),
        CheckConstraint("length(destination_country) = 2 AND "
                        "destination_country = upper(destination_country)",
                        name="ck_erp_yunexpress_receipt_country"),
        CheckConstraint("length(trim(tracking_no)) > 0",
                        name="ck_erp_yunexpress_receipt_tracking"),
        CheckConstraint("length(payload_sha256) = 64",
                        name="ck_erp_yunexpress_receipt_payload_hash"),
        *(CheckConstraint(expression, name=name)
          for name, expression in YUNEXPRESS_BOOKING_RECEIPT_CHECKS),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    batch_id: Mapped[str] = mapped_column(String(36), index=True)
    saga_id: Mapped[str] = mapped_column(String(36), index=True)
    order_id: Mapped[str] = mapped_column(String(64), index=True)
    provider: Mapped[str] = mapped_column(String(32), default="yunexpress")
    service_code: Mapped[str] = mapped_column(String(128), default="")
    customer_order_no: Mapped[str] = mapped_column(String(64), default="")
    destination_country: Mapped[str] = mapped_column(String(2), default="")
    tracking_no: Mapped[str] = mapped_column(String(128), default="")
    payload_sha256: Mapped[str] = mapped_column(String(64), default="")
    # This is the UTC instant at which ERP accepted a provider-issued waybill
    # response.  YunExpress does not provide a trustworthy server timestamp in
    # the normalized DTO, so this must not be presented as provider-clock time.
    provider_accepted_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    # The PostgreSQL storage guard makes this row append-only after INSERT;
    # ``updated_at`` is retained for schema compatibility and stays equal to
    # its insertion-time value in normal receipt creation.
    status: Mapped[str] = mapped_column(String(24), default="accepted", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                  onupdate=now)
