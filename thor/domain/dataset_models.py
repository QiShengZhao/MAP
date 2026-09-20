"""Dataset Registry metadata authority (phase 3E0-1).

The dataset bytes live in the raw Lake (Parquet); these four tables are the
transactional metadata authority: dataset identity, immutable versions, named
splits and sample-level governance.  They intentionally live outside the
legacy ``domain.models`` hotspot.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import (Boolean, CheckConstraint, DateTime, Float, ForeignKey,
                        Index, Integer, JSON, String, Text, UniqueConstraint,
                        event, inspect)
from sqlalchemy.orm import Mapped, mapped_column

from thor.domain.models import Base, now, uid


DATASET_TYPES: set[str] = {
    "sft", "preference", "tool_use", "planning", "agent_trajectory",
    "failure", "hard_example", "evaluation", "regression", "reward",
    "rag", "synthetic", "distillation",
}
DATASET_ENVS = ("sim", "prod")
DATASET_STATUSES = ("draft", "approved", "archived")
DATASET_VERSION_STATUSES = ("draft", "approved", "frozen", "archived")
SPLIT_NAMES = ("train", "eval", "test", "validation", "held_out")
CONSENT_SCOPES = ("none", "own_models", "shared_models", "absent")


class Dataset(Base):
    """A named dataset asset; bytes are addressed by its versions."""

    __tablename__ = "datasets"
    __table_args__ = (
        UniqueConstraint("tenant_id", "name", name="uq_datasets_tenant_name"),
        CheckConstraint("length(trim(tenant_id)) > 0",
                        name="ck_datasets_tenant_required"),
        CheckConstraint("length(trim(name)) > 0",
                        name="ck_datasets_name_required"),
        CheckConstraint(
            "dataset_type IN ('sft','preference','tool_use','planning',"
            "'agent_trajectory','failure','hard_example','evaluation',"
            "'regression','reward','rag','synthetic','distillation')",
            name="ck_datasets_type"),
        CheckConstraint("status IN ('draft','approved','archived')",
                        name="ck_datasets_status"),
        Index("ix_datasets_tenant_status", "tenant_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    dataset_type: Mapped[str] = mapped_column(String(32), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft")
    policy: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    retention: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    created_by: Mapped[str] = mapped_column(String(36), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class DatasetVersion(Base):
    """Versioned manifest; a frozen version is immutable thereafter."""

    __tablename__ = "dataset_versions"
    __table_args__ = (
        UniqueConstraint("dataset_id", "version", name="uq_dataset_versions_dataset_version"),
        CheckConstraint("version >= 1", name="ck_dataset_versions_version_positive"),
        CheckConstraint("sample_count >= 0", name="ck_dataset_versions_sample_count"),
        CheckConstraint("quality_score >= 0 AND quality_score <= 1",
                        name="ck_dataset_versions_quality_score"),
        CheckConstraint("env IN ('sim','prod')", name="ck_dataset_versions_env"),
        CheckConstraint("status IN ('draft','approved','frozen','archived')",
                        name="ck_dataset_versions_status"),
        Index("ix_dataset_versions_tenant_env", "tenant_id", "env"),
        Index("ix_dataset_versions_dataset_status", "dataset_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    dataset_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("datasets.id", ondelete="CASCADE"), nullable=False,
        index=True)
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    env: Mapped[str] = mapped_column(String(8), nullable=False, index=True)
    manifest_uri: Mapped[str] = mapped_column(String(512), nullable=False)
    manifest_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    sample_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    quality_score: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft")
    is_frozen: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    policy_snapshot: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    lineage: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_by: Mapped[str] = mapped_column(String(36), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    approved_by: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    approved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    approval_reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    proposal_ref: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    frozen_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    @property
    def reason(self) -> str:
        """Short alias matching the approval credential vocabulary."""
        return self.approval_reason

    @reason.setter
    def reason(self, value: str) -> None:
        self.approval_reason = value


@event.listens_for(DatasetVersion, "before_update")
def _reject_frozen_version_mutation(_mapper, _connection, target: DatasetVersion) -> None:
    """Permit the first transition to frozen, then reject all later writes."""
    state = inspect(target)
    frozen_history = state.attrs.is_frozen.history
    if True in frozen_history.deleted or (
            target.is_frozen and not frozen_history.has_changes()):
        raise ValueError("frozen dataset version is immutable")


class Split(Base):
    """A named split in one dataset version (train/eval/test/held-out)."""

    __tablename__ = "dataset_splits"
    __table_args__ = (
        UniqueConstraint("dataset_version_id", "name",
                         name="uq_dataset_splits_version_name"),
        CheckConstraint("name IN ('train','eval','test','validation','held_out')",
                        name="ck_dataset_splits_name"),
        CheckConstraint("sample_count >= 0", name="ck_dataset_splits_sample_count"),
        CheckConstraint("env IN ('sim','prod')", name="ck_dataset_splits_env"),
        Index("ix_dataset_splits_tenant_env", "tenant_id", "env"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    dataset_version_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("dataset_versions.id", ondelete="CASCADE"),
        nullable=False, index=True)
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    env: Mapped[str] = mapped_column(String(8), nullable=False)
    name: Mapped[str] = mapped_column(String(16), nullable=False)
    sample_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    manifest_uri: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Sample(Base):
    """Sample metadata and governance fields; payload remains in Parquet."""

    __tablename__ = "dataset_samples"
    __table_args__ = (
        CheckConstraint("length(trim(tenant_id)) > 0",
                        name="ck_dataset_samples_tenant_required"),
        CheckConstraint("length(trim(source)) > 0",
                        name="ck_dataset_samples_source_required"),
        CheckConstraint("consent_scope IN ('none','own_models','shared_models','absent')",
                        name="ck_dataset_samples_consent_scope"),
        CheckConstraint("env IN ('sim','prod')", name="ck_dataset_samples_env"),
        CheckConstraint("quality_score >= 0 AND quality_score <= 1",
                        name="ck_dataset_samples_quality_score"),
        CheckConstraint("length(trim(privacy_class)) > 0",
                        name="ck_dataset_samples_privacy_class"),
        CheckConstraint("length(trim(redaction_version)) > 0",
                        name="ck_dataset_samples_redaction_version"),
        CheckConstraint("length(trim(label_source)) > 0",
                        name="ck_dataset_samples_label_source"),
        CheckConstraint("length(trim(retention)) > 0",
                        name="ck_dataset_samples_retention"),
        CheckConstraint(
            "source != 'synthetic' OR ("
            "length(trim(generator_model)) > 0 AND "
            "length(trim(generator_version)) > 0 AND "
            "length(trim(generation_prompt)) > 0 AND "
            "generation_time IS NOT NULL)",
            name="ck_dataset_samples_synthetic_markers"),
        Index("ix_dataset_samples_tenant_env", "tenant_id", "env"),
        Index("ix_dataset_samples_dataset_version", "dataset_id", "dataset_version_id"),
        Index("ix_dataset_samples_consent", "tenant_id", "consent_scope"),
    )

    sample_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False)
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    consent_scope: Mapped[str] = mapped_column(String(24), nullable=False, default="none")
    trajectory_id: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    dataset_id: Mapped[str] = mapped_column(String(36), nullable=False, default="")
    dataset_version_id: Mapped[str] = mapped_column(String(36), nullable=False, default="")
    split_id: Mapped[str] = mapped_column(String(36), nullable=False, default="")
    env: Mapped[str] = mapped_column(String(8), nullable=False)
    privacy_class: Mapped[str] = mapped_column(String(32), nullable=False)
    redaction_version: Mapped[str] = mapped_column(String(64), nullable=False)
    label_source: Mapped[str] = mapped_column(String(64), nullable=False)
    quality_score: Mapped[float] = mapped_column(Float, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now)
    retention: Mapped[str] = mapped_column(String(32), nullable=False)
    content_uri: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    content_hash: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    metadata_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    generator_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    generator_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    generation_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    generation_time: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


# Readable aliases used by Dataset Registry consumers.
DatasetSample = Sample
DatasetSplit = Split
