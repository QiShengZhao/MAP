"""PLATFORM-owned signal observations and atomic owner cursor checkpoints.

Import these models in the parent's model-registration/migration integration.
No application owner ORM, credential, or foreign-database relationship lives here.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, Index, Integer, JSON, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from thor.domain.models import Base, now, uid


class ConnectorCheckpoint(Base):
    __tablename__ = "thor_connector_checkpoints"
    __table_args__ = (
        UniqueConstraint("tenant_id", "env", "application_id", "source_id",
                         name="uq_thor_connector_checkpoint_scope"),
        CheckConstraint("env IN ('sim','prod')", name="ck_thor_connector_checkpoint_env"),
        CheckConstraint("schema_version = 1", name="ck_thor_connector_checkpoint_schema"),
        CheckConstraint("length(tenant_id) > 0 AND length(application_id) > 0 AND length(source_id) > 0",
                        name="ck_thor_connector_checkpoint_scope"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False)
    env: Mapped[str] = mapped_column(String(8), nullable=False)
    application_id: Mapped[str] = mapped_column(String(128), nullable=False)
    source_id: Mapped[str] = mapped_column(String(128), nullable=False)
    connector_id: Mapped[str] = mapped_column(String(128), nullable=False)
    # Pin the owner identity; rotating a connector credential does not reset state.
    owner_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    published_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    event_id: Mapped[str] = mapped_column(String(36), nullable=False, default="")
    caught_up_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class SignalObservation(Base):
    __tablename__ = "thor_signal_observations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "env", "application_id", "source_id", "source_event_id",
                         name="uq_thor_signal_observation_source"),
        CheckConstraint("env IN ('sim','prod')", name="ck_thor_signal_observation_env"),
        CheckConstraint("schema_version = 1", name="ck_thor_signal_observation_schema"),
        CheckConstraint("length(tenant_id) > 0 AND length(application_id) > 0 AND length(source_id) > 0",
                        name="ck_thor_signal_observation_scope"),
        Index("ix_thor_signal_observation_window", "tenant_id", "env", "application_id",
              "source_id", "occurred_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False)
    env: Mapped[str] = mapped_column(String(8), nullable=False)
    application_id: Mapped[str] = mapped_column(String(128), nullable=False)
    source_id: Mapped[str] = mapped_column(String(128), nullable=False)
    source_event_id: Mapped[str] = mapped_column(String(36), nullable=False)
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    published_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    ingested_at: Mapped[datetime] = mapped_column(DateTime, default=now)
