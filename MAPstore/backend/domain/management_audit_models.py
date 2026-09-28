"""Independent Catalog/Order management audits in the Commerce registry.

The parent release must register each table with its owner and migrate it in
that owner's database, including tenant RLS and append-only runtime grants.
There are deliberately no cross-database identity foreign keys.
"""
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, Index, JSON, String
from sqlalchemy.orm import Mapped, mapped_column

from MAPstore.core.db_base import Base, now, uid


class _ManagementAuditFields:
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(36), nullable=False)
    actor_kind: Mapped[str] = mapped_column(String(24), nullable=False)
    target_owner: Mapped[str] = mapped_column(String(16), nullable=False)
    method: Mapped[str] = mapped_column(String(8), nullable=False)
    action: Mapped[str] = mapped_column(String(128), nullable=False)
    request_id: Mapped[str] = mapped_column(String(128), nullable=False)
    operations: Mapped[list] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, nullable=False)


class CatalogManagementAudit(_ManagementAuditFields, Base):
    __tablename__ = "catalog_management_audits"
    __table_args__ = (
        Index("ix_catalog_management_audit_tenant_created", "tenant_id", "created_at", "id"),
        CheckConstraint("target_owner = 'catalog'", name="ck_catalog_management_audit_owner"),
        CheckConstraint("actor_kind = 'user' AND length(actor_id) BETWEEN 1 AND 36 "
                        "AND length(tenant_id) BETWEEN 1 AND 36",
                        name="ck_catalog_management_audit_identity"),
    )


class OrderManagementAudit(_ManagementAuditFields, Base):
    __tablename__ = "order_management_audits"
    __table_args__ = (
        Index("ix_order_management_audit_tenant_created", "tenant_id", "created_at", "id"),
        CheckConstraint("target_owner = 'order'", name="ck_order_management_audit_owner"),
        CheckConstraint("actor_kind = 'user' AND length(actor_id) BETWEEN 1 AND 36 "
                        "AND length(tenant_id) BETWEEN 1 AND 36",
                        name="ck_order_management_audit_identity"),
    )
