"""Persistent 3D2 execution evidence and Registry reports.

These are intentionally separate from ``intelligence_models``: the latter is
the Experiment Service authority (3D0/3D1), while these append-only facts are
produced by the shadow/analysis runtime (3D2).
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import (Boolean, CheckConstraint, DateTime, Float, Index,
                        Integer, JSON, String, UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column

from thor.domain.models import Base, now, uid


class ShadowDecision(Base):
    """One immutable production-vs-shadow decision pair and counterfactual."""

    __tablename__ = "experiment_shadow_decisions"
    __table_args__ = (
        CheckConstraint("length(trim(env)) > 0", name="ck_shadow_decisions_env_required"),
        UniqueConstraint("experiment_id", "tenant_id", "unit_id", "observed_at",
                         name="uq_shadow_decision_unit_window"),
        Index("ix_shadow_decisions_experiment_window", "experiment_id", "env",
              "observed_at"),
        Index("ix_shadow_decisions_tenant_window", "tenant_id", "env",
              "observed_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    experiment_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    env: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    unit_id: Mapped[str] = mapped_column(String(255), nullable=False)
    candidate_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    production_variant: Mapped[str] = mapped_column(String(64), nullable=False)
    shadow_variant: Mapped[str] = mapped_column(String(64), nullable=False)
    production_decision: Mapped[dict] = mapped_column(JSON, nullable=False)
    shadow_decision: Mapped[dict] = mapped_column(JSON, nullable=False)
    decision_match: Mapped[bool] = mapped_column(Boolean, nullable=False)
    production_outcome: Mapped[float | None] = mapped_column(Float, nullable=True)
    counterfactual_outcome: Mapped[float | None] = mapped_column(Float, nullable=True)
    observed_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class ExperimentReport(Base):
    """A/B conclusion registered by metric identity, not caller SQL."""

    __tablename__ = "experiment_reports"
    __table_args__ = (
        CheckConstraint("length(trim(env)) > 0", name="ck_experiment_reports_env_required"),
        Index("ix_experiment_reports_experiment_metric", "experiment_id", "metric_name"),
        Index("ix_experiment_reports_tenant_env", "tenant_id", "env"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    experiment_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    metric_name: Mapped[str] = mapped_column(String(128), nullable=False)
    metric_source: Mapped[str] = mapped_column(String(200), nullable=False)
    metric_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    env: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    control_n: Mapped[int] = mapped_column(Integer, nullable=False)
    variant_n: Mapped[int] = mapped_column(Integer, nullable=False)
    control_mean: Mapped[float | None] = mapped_column(Float, nullable=True)
    variant_mean: Mapped[float | None] = mapped_column(Float, nullable=True)
    uplift: Mapped[float | None] = mapped_column(Float, nullable=True)
    p_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    significant: Mapped[bool] = mapped_column(Boolean, nullable=False)
    guardrails_passed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    eligible_for_promotion: Mapped[bool] = mapped_column(Boolean, nullable=False)
    guardrails: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
