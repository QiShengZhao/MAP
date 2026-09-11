"""Durable PLATFORM webhook receipts for subscription billing.

Commerce payment receipts belong to the ORDER authority.  Subscription
billing mutates ``BillingAccount`` on PLATFORM, so its idempotency record must
live in the same database and commit in the same transaction.  A committed
row therefore means the corresponding billing mutation committed as well.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, Index, String, event
from sqlalchemy.orm import Mapped, mapped_column

from thor.domain.models import Base, now


class BillingWebhookReceipt(Base):
    """Append-only proof that one provider event finished processing."""

    __tablename__ = "billing_webhook_receipts"
    __table_args__ = (
        CheckConstraint("length(trim(provider)) > 0",
                        name="ck_billing_webhook_receipts_provider_required"),
        CheckConstraint("length(trim(event_id)) > 0",
                        name="ck_billing_webhook_receipts_event_required"),
        CheckConstraint("length(trim(tenant_id)) > 0",
                        name="ck_billing_webhook_receipts_tenant_required"),
        CheckConstraint("length(payload_digest) = 64",
                        name="ck_billing_webhook_receipts_digest_sha256"),
        Index("ix_billing_webhook_receipts_tenant_created",
              "tenant_id", "created_at"),
    )

    provider: Mapped[str] = mapped_column(String(32), primary_key=True)
    event_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False,
                                            index=True)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False,
                                                  default=now)


@event.listens_for(BillingWebhookReceipt, "before_update")
def _billing_webhook_receipt_cannot_change(_mapper, _connection,
                                            _target) -> None:
    raise ValueError("billing webhook receipts are append-only")


@event.listens_for(BillingWebhookReceipt, "before_delete")
def _billing_webhook_receipt_cannot_be_deleted(_mapper, _connection,
                                                _target) -> None:
    raise ValueError("billing webhook receipts cannot be deleted")
