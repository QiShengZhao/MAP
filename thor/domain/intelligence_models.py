"""Experiment Platform persistence models (phase 3D0/3D1).

The experiment service is the authority for these records.  The ORM classes
are intentionally kept in their own module: experiments are platform
governance data, not business-domain tables and must not be added to the
legacy ``domain.models`` hotspot.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import (Boolean, CheckConstraint, DateTime, Float, Index,
                        Integer, JSON, String, Text, UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column

from thor.domain.models import Base, now, uid


class Experiment(Base):
    __tablename__ = "experiments"
    __table_args__ = (
        CheckConstraint("length(trim(env)) > 0", name="ck_experiments_env_required"),
        CheckConstraint("length(trim(unit_type)) > 0", name="ck_experiments_unit_required"),
        UniqueConstraint("tenant_id", "name", "env", name="uq_experiments_tenant_name_env"),
        Index("ix_experiments_tenant_env_status", "tenant_id", "env", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    domain: Mapped[str] = mapped_column(String(64), nullable=False)
    env: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    unit_type: Mapped[str] = mapped_column(String(64), nullable=False)
    playbook_id: Mapped[str] = mapped_column(String(200), default="")
    candidate_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    mode: Mapped[str] = mapped_column(String(32), default="ab")
    status: Mapped[str] = mapped_column(String(24), default="draft", index=True)
    # This is policy/configuration, not a metric definition.  Metric names in
    # ``metrics`` and GuardrailMetric.metric_name are Registry identities only.
    metrics: Mapped[list] = mapped_column(JSON, default=list)
    traffic_policy: Mapped[dict] = mapped_column(JSON, default=dict)
    observation_window: Mapped[str] = mapped_column(String(32), default="7d")
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_by: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    stopped_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Variant(Base):
    __tablename__ = "experiment_variants"
    __table_args__ = (
        UniqueConstraint("experiment_id", "key", name="uq_experiment_variants_experiment_key"),
        CheckConstraint("allocation > 0 AND allocation <= 1", name="ck_experiment_variants_allocation"),
        Index("ix_experiment_variants_experiment", "experiment_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    experiment_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    key: Mapped[str] = mapped_column(String(64), nullable=False)
    candidate_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    is_control: Mapped[bool] = mapped_column(Boolean, default=False)
    allocation: Mapped[float] = mapped_column(Float, default=0.5)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Assignment(Base):
    __tablename__ = "experiment_assignments"
    __table_args__ = (
        UniqueConstraint("experiment_id", "tenant_id", "unit_type", "unit_key",
                         name="uq_experiment_assignments_unit"),
        Index("ix_experiment_assignments_tenant_unit", "tenant_id", "unit_type", "unit_key"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    experiment_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    env: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    unit_type: Mapped[str] = mapped_column(String(64), nullable=False)
    unit_key: Mapped[str] = mapped_column(String(255), nullable=False)
    variant_key: Mapped[str] = mapped_column(String(64), nullable=False)
    assignment_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class GuardrailMetric(Base):
    __tablename__ = "experiment_guardrail_metrics"
    __table_args__ = (
        UniqueConstraint("experiment_id", "metric_name", name="uq_experiment_guardrail_metric"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    experiment_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    # Metric Registry identity; this table deliberately has no SQL column.
    metric_name: Mapped[str] = mapped_column(String(128), nullable=False)
    healthy_direction: Mapped[str] = mapped_column(String(8), nullable=False)
    max_degradation: Mapped[float] = mapped_column(Float, default=0.0)
    observation_window: Mapped[str] = mapped_column(String(32), default="7d")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class StopCondition(Base):
    __tablename__ = "experiment_stop_conditions"
    __table_args__ = (
        Index("ix_experiment_stop_conditions_experiment", "experiment_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    experiment_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    condition_type: Mapped[str] = mapped_column(String(64), nullable=False)
    config: Mapped[dict] = mapped_column(JSON, default=dict)
    consecutive_windows: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(24), default="armed")
    triggered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class HoldoutMember(Base):
    """Permanent traffic holdout membership.

    Membership is materialized after deterministic hashing, so it remains
    stable for longer than any experiment observation window and cannot be
    silently re-randomized by changing an experiment's traffic policy.
    """
    __tablename__ = "experiment_holdout_members"
    __table_args__ = (
        UniqueConstraint("tenant_id", "env", "unit_type", "unit_key",
                         name="uq_experiment_holdout_member"),
        Index("ix_experiment_holdout_tenant_unit", "tenant_id", "unit_type", "unit_key"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    env: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    unit_type: Mapped[str] = mapped_column(String(64), nullable=False)
    unit_key: Mapped[str] = mapped_column(String(255), nullable=False)
    ratio: Mapped[float] = mapped_column(Float, default=0.10)
    reason: Mapped[str] = mapped_column(Text, default="permanent_holdout")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


# Explicit aliases make the persistence contract readable to callers that
# distinguish an ORM row from a domain object, without adding parallel tables.
ExperimentRecord = Experiment
VariantRecord = Variant
AssignmentRecord = Assignment
GuardrailMetricRecord = GuardrailMetric
StopConditionRecord = StopCondition
HoldoutMemberRecord = HoldoutMember
