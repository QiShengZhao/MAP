"""3E0-1 Dataset Registry metadata authority (four tables)."""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

from thor_platform.db import RLS_SQL

revision: str = "0145"
down_revision: Union[str, None] = "0130"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has(name: str) -> bool:
    return inspect(op.get_bind()).has_table(name)


def upgrade() -> None:
    if not _has("datasets"):
        op.create_table(
            "datasets",
            sa.Column("id", sa.String(36), nullable=False),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("dataset_type", sa.String(32), nullable=False),
            sa.Column("description", sa.Text(), nullable=False, server_default=""),
            sa.Column("status", sa.String(16), nullable=False, server_default="draft"),
            sa.Column("policy", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
            sa.Column("retention", sa.String(32), nullable=False, server_default=""),
            sa.Column("created_by", sa.String(36), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.Column("updated_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("tenant_id", "name", name="uq_datasets_tenant_name"),
            sa.CheckConstraint("length(trim(tenant_id)) > 0",
                              name="ck_datasets_tenant_required"),
            sa.CheckConstraint("length(trim(name)) > 0",
                              name="ck_datasets_name_required"),
            sa.CheckConstraint(
                "dataset_type IN ('sft','preference','tool_use','planning',"
                "'agent_trajectory','failure','hard_example','evaluation',"
                "'regression','reward','rag','synthetic','distillation')",
                name="ck_datasets_type"),
            sa.CheckConstraint("status IN ('draft','approved','archived')",
                              name="ck_datasets_status"),
        )
        op.create_index("ix_datasets_tenant_id", "datasets", ["tenant_id"])
        op.create_index("ix_datasets_tenant_status", "datasets", ["tenant_id", "status"])

    if not _has("dataset_versions"):
        op.create_table(
            "dataset_versions",
            sa.Column("id", sa.String(36), nullable=False),
            sa.Column("dataset_id", sa.String(36), nullable=False),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False),
            sa.Column("env", sa.String(8), nullable=False),
            sa.Column("manifest_uri", sa.String(512), nullable=False),
            sa.Column("manifest_hash", sa.String(128), nullable=False),
            sa.Column("sample_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("quality_score", sa.Float(), nullable=False, server_default="0"),
            sa.Column("status", sa.String(16), nullable=False, server_default="draft"),
            sa.Column("is_frozen", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("policy_snapshot", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
            sa.Column("lineage", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
            sa.Column("created_by", sa.String(36), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.Column("frozen_at", sa.DateTime(), nullable=True),
            sa.PrimaryKeyConstraint("id"),
            sa.ForeignKeyConstraint(["dataset_id"], ["datasets.id"],
                                    ondelete="CASCADE"),
            sa.UniqueConstraint("dataset_id", "version",
                                name="uq_dataset_versions_dataset_version"),
            sa.CheckConstraint("version >= 1",
                              name="ck_dataset_versions_version_positive"),
            sa.CheckConstraint("sample_count >= 0",
                              name="ck_dataset_versions_sample_count"),
            sa.CheckConstraint("quality_score >= 0 AND quality_score <= 1",
                              name="ck_dataset_versions_quality_score"),
            sa.CheckConstraint("env IN ('sim','prod')",
                              name="ck_dataset_versions_env"),
            sa.CheckConstraint("status IN ('draft','approved','frozen','archived')",
                              name="ck_dataset_versions_status"),
        )
        for name, columns in (
            ("ix_dataset_versions_dataset_id", ["dataset_id"]),
            ("ix_dataset_versions_tenant_id", ["tenant_id"]),
            ("ix_dataset_versions_env", ["env"]),
            ("ix_dataset_versions_tenant_env", ["tenant_id", "env"]),
            ("ix_dataset_versions_dataset_status", ["dataset_id", "status"]),
        ):
            op.create_index(name, "dataset_versions", columns)

    if not _has("dataset_splits"):
        op.create_table(
            "dataset_splits",
            sa.Column("id", sa.String(36), nullable=False),
            sa.Column("dataset_version_id", sa.String(36), nullable=False),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("env", sa.String(8), nullable=False),
            sa.Column("name", sa.String(16), nullable=False),
            sa.Column("sample_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("manifest_uri", sa.String(512), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.PrimaryKeyConstraint("id"),
            sa.ForeignKeyConstraint(["dataset_version_id"],
                                    ["dataset_versions.id"], ondelete="CASCADE"),
            sa.UniqueConstraint("dataset_version_id", "name",
                                name="uq_dataset_splits_version_name"),
            sa.CheckConstraint("name IN ('train','eval','test','validation','held_out')",
                              name="ck_dataset_splits_name"),
            sa.CheckConstraint("sample_count >= 0",
                              name="ck_dataset_splits_sample_count"),
            sa.CheckConstraint("env IN ('sim','prod')",
                              name="ck_dataset_splits_env"),
        )
        for name, columns in (
            ("ix_dataset_splits_dataset_version_id", ["dataset_version_id"]),
            ("ix_dataset_splits_tenant_id", ["tenant_id"]),
            ("ix_dataset_splits_tenant_env", ["tenant_id", "env"]),
        ):
            op.create_index(name, "dataset_splits", columns)

    if not _has("dataset_samples"):
        op.create_table(
            "dataset_samples",
            sa.Column("sample_id", sa.String(128), nullable=False),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("source", sa.String(32), nullable=False),
            sa.Column("consent_scope", sa.String(24), nullable=False,
                      server_default="none"),
            sa.Column("trajectory_id", sa.String(128), nullable=False,
                      server_default=""),
            sa.Column("dataset_id", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("dataset_version_id", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("split_id", sa.String(36), nullable=False, server_default=""),
            sa.Column("env", sa.String(8), nullable=False),
            sa.Column("privacy_class", sa.String(32), nullable=False),
            sa.Column("redaction_version", sa.String(64), nullable=False),
            sa.Column("label_source", sa.String(64), nullable=False),
            sa.Column("quality_score", sa.Float(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.Column("retention", sa.String(32), nullable=False),
            sa.Column("content_uri", sa.String(512), nullable=False,
                      server_default=""),
            sa.Column("content_hash", sa.String(128), nullable=False,
                      server_default=""),
            sa.Column("metadata_json", sa.JSON(), nullable=False,
                      server_default=sa.text("'{}'")),
            sa.Column("generator_model", sa.String(128), nullable=True),
            sa.Column("generator_version", sa.String(64), nullable=True),
            sa.Column("generation_prompt", sa.Text(), nullable=True),
            sa.Column("generation_time", sa.DateTime(), nullable=True),
            sa.PrimaryKeyConstraint("sample_id"),
            sa.CheckConstraint("length(trim(tenant_id)) > 0",
                              name="ck_dataset_samples_tenant_required"),
            sa.CheckConstraint("length(trim(source)) > 0",
                              name="ck_dataset_samples_source_required"),
            sa.CheckConstraint(
                "consent_scope IN ('none','own_models','shared_models','absent')",
                name="ck_dataset_samples_consent_scope"),
            sa.CheckConstraint("env IN ('sim','prod')",
                              name="ck_dataset_samples_env"),
            sa.CheckConstraint("quality_score >= 0 AND quality_score <= 1",
                              name="ck_dataset_samples_quality_score"),
            sa.CheckConstraint("length(trim(privacy_class)) > 0",
                              name="ck_dataset_samples_privacy_class"),
            sa.CheckConstraint("length(trim(redaction_version)) > 0",
                              name="ck_dataset_samples_redaction_version"),
            sa.CheckConstraint("length(trim(label_source)) > 0",
                              name="ck_dataset_samples_label_source"),
            sa.CheckConstraint("length(trim(retention)) > 0",
                              name="ck_dataset_samples_retention"),
            sa.CheckConstraint(
                "source != 'synthetic' OR ("
                "length(trim(generator_model)) > 0 AND "
                "length(trim(generator_version)) > 0 AND "
                "length(trim(generation_prompt)) > 0 AND "
                "generation_time IS NOT NULL)",
                name="ck_dataset_samples_synthetic_markers"),
        )
        for name, columns in (
            ("ix_dataset_samples_tenant_id", ["tenant_id"]),
            ("ix_dataset_samples_env", ["env"]),
            ("ix_dataset_samples_tenant_env", ["tenant_id", "env"]),
            ("ix_dataset_samples_dataset_id", ["dataset_id"]),
            ("ix_dataset_samples_dataset_version_id", ["dataset_version_id"]),
            ("ix_dataset_samples_dataset_version", ["dataset_id", "dataset_version_id"]),
            ("ix_dataset_samples_consent", ["tenant_id", "consent_scope"]),
        ):
            op.create_index(name, "dataset_samples", columns)

    if op.get_bind().dialect.name == "postgresql":
        op.execute(RLS_SQL)


def downgrade() -> None:
    for name in ("dataset_samples", "dataset_splits", "dataset_versions", "datasets"):
        if _has(name):
            op.drop_table(name)
