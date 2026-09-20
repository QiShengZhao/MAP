"""3I4 持久化数据质量规则、运行结果和告警。"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import (Boolean, DateTime, Float, Index, Integer, JSON, String,
                        Text, UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column

from thor.domain.models import Base, now, uid


class DataQualityRule(Base):
    __tablename__ = "data_quality_rules"
    __table_args__ = (
        UniqueConstraint("tenant_id", "rule_id", name="uq_dq_rules_tenant_rule"),
        Index("ix_dq_rules_table", "tenant_id", "table_name"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    # 空 tenant_id 是平台核心规则；检查作业用 service session 读取它。
    tenant_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    rule_id: Mapped[str] = mapped_column(String(128))
    table_name: Mapped[str] = mapped_column(String(128), index=True)
    rule_type: Mapped[str] = mapped_column(String(24))
    threshold: Mapped[float] = mapped_column(Float, default=0)
    severity: Mapped[str] = mapped_column(String(16), default="critical")
    description: Mapped[str] = mapped_column(Text, default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class DataQualityRun(Base):
    __tablename__ = "data_quality_runs"
    __table_args__ = (
        Index("ix_dq_runs_tenant_table_checked", "tenant_id", "table_name", "checked_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    table_name: Mapped[str] = mapped_column(String(128), index=True)
    score: Mapped[float] = mapped_column(Float, default=100)
    status: Mapped[str] = mapped_column(String(16), default="healthy", index=True)
    observations: Mapped[dict] = mapped_column(JSON, default=dict)
    checks: Mapped[list] = mapped_column(JSON, default=list)
    checked_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class DataQualityAlert(Base):
    __tablename__ = "data_quality_alerts"
    __table_args__ = (
        UniqueConstraint("run_id", "rule_id", name="uq_dq_alerts_run_rule"),
        Index("ix_dq_alerts_tenant_created", "tenant_id", "created_at"),
        Index("ix_dq_alerts_tenant_status", "tenant_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    run_id: Mapped[str] = mapped_column(String(36), index=True)
    tenant_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    table_name: Mapped[str] = mapped_column(String(128), index=True)
    rule_id: Mapped[str] = mapped_column(String(128))
    severity: Mapped[str] = mapped_column(String(16), default="critical")
    message: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(16), default="open", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

