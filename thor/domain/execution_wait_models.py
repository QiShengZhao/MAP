"""Durable parent/child wait and result-delivery facts."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (CheckConstraint, DateTime, Index, Integer, JSON,
                        String, Text, UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column

from thor_platform.db_base import Base, now, uid


class ExecutionWait(Base):
    """One durable join from a parent node to one child execution."""

    __tablename__ = "execution_waits"
    __table_args__ = (
        CheckConstraint(
            "parent_execution_kind IN ('run', 'workflow_run')",
            name="ck_execution_waits_parent_kind"),
        CheckConstraint(
            "child_execution_kind IN ('run', 'workflow_run')",
            name="ck_execution_waits_child_kind"),
        CheckConstraint(
            "status IN ('pending', 'ready', 'consumed', 'cancelled')",
            name="ck_execution_waits_status"),
        UniqueConstraint("invocation_id",
                         name="uq_execution_waits_invocation"),
        UniqueConstraint(
            "tenant_id", "parent_execution_kind", "parent_execution_id",
            "parent_node_id", name="uq_execution_waits_parent_node"),
        Index("ix_execution_waits_child", "tenant_id",
              "child_execution_kind", "child_execution_id"),
        Index("ix_execution_waits_parent_status", "tenant_id",
              "parent_execution_id", "status"),
        Index("ix_execution_waits_recovery", "status", "deadline_at",
              "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36))
    invocation_id: Mapped[str] = mapped_column(String(36))
    parent_execution_kind: Mapped[str] = mapped_column(String(32))
    parent_execution_id: Mapped[str] = mapped_column(String(36))
    parent_node_id: Mapped[str] = mapped_column(String(128))
    child_execution_kind: Mapped[str] = mapped_column(String(32))
    child_execution_id: Mapped[str] = mapped_column(String(36))
    status: Mapped[str] = mapped_column(String(16), default="pending")
    resume_generation: Mapped[int] = mapped_column(Integer, default=0)
    deadline_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                          nullable=True)
    result_status: Mapped[str] = mapped_column(String(32), default="")
    result: Mapped[dict] = mapped_column(JSON, default=dict)
    error: Mapped[str] = mapped_column(Text, default="")
    settled_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                         nullable=True)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                          nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)
