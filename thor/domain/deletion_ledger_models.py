"""Durable, secret-free deletion-request ledger models (3H5).

These rows record coordination evidence only.  They never store deletion
payloads, target lists, object names, SQL, credentials, or a layer's raw
response; physical deletion remains owned by the respective PG/Lake/Doris/
Dataset authorities.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from thor.domain.models import Base, now, uid


class DeletionRequestRecord(Base):
    __tablename__ = "deletion_request_ledger"
    __table_args__ = (
        UniqueConstraint("request_id", name="uq_deletion_request_ledger_request_id"),
        CheckConstraint("length(trim(request_id)) > 0", name="ck_deletion_ledger_request_required"),
        CheckConstraint("length(trim(tenant_id)) > 0", name="ck_deletion_ledger_tenant_required"),
        CheckConstraint("env IN ('sim','prod')", name="ck_deletion_ledger_env"),
        CheckConstraint("scope = 'full'", name="ck_deletion_ledger_scope"),
        CheckConstraint("length(fingerprint) = 64", name="ck_deletion_ledger_fingerprint"),
        CheckConstraint("status IN ('pending','partial','failed','completed')",
                        name="ck_deletion_ledger_status"),
        Index("ix_deletion_ledger_tenant_env_status", "tenant_id", "env", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    request_id: Mapped[str] = mapped_column(String(128), nullable=False)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    env: Mapped[str] = mapped_column(String(8), nullable=False, index=True)
    scope: Mapped[str] = mapped_column(String(16), nullable=False)
    approval_ref: Mapped[str] = mapped_column(String(256), nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now,
                                                   onupdate=now)


class DeletionLayerRecord(Base):
    __tablename__ = "deletion_layer_ledger"
    __table_args__ = (
        UniqueConstraint("request_record_id", "layer", name="uq_deletion_layer_ledger_request_layer"),
        CheckConstraint("layer IN ('pg','lake','doris','dataset')",
                        name="ck_deletion_layer_ledger_layer"),
        CheckConstraint("state IN ('pending','completed','failed')",
                        name="ck_deletion_layer_ledger_state"),
        CheckConstraint("length(trim(receipt_id)) > 0", name="ck_deletion_layer_receipt_required"),
        CheckConstraint("length(summary_sha256) = 64", name="ck_deletion_layer_summary_hash"),
        Index("ix_deletion_layer_ledger_request", "request_record_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    request_record_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("deletion_request_ledger.id", ondelete="CASCADE"), nullable=False)
    layer: Mapped[str] = mapped_column(String(16), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    # Empty pending receipt fields are deterministic, secret-free sentinels;
    # completed/failed updates replace both with validated opaque summaries.
    receipt_id: Mapped[str] = mapped_column(String(128), nullable=False, default="pending")
    summary_sha256: Mapped[str] = mapped_column(String(64), nullable=False,
                                                  default="0" * 64)
    recorded_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now)


__all__ = ["DeletionLayerRecord", "DeletionRequestRecord"]
