"""3E3-1 Model Registry authority: eight entities and deployment state machine."""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

from thor_platform.db import RLS_SQL


revision: str = "0147"
down_revision: Union[str, None] = "0146"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has(name: str) -> bool:
    return inspect(op.get_bind()).has_table(name)


def upgrade() -> None:
    bind = op.get_bind()

    if not _has("model_providers"):
        op.create_table(
            "model_providers",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("env", sa.String(16), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("provider_type", sa.String(32), nullable=False),
            sa.Column("endpoint_uri", sa.String(512), nullable=False, server_default=""),
            sa.Column("config", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
            sa.Column("status", sa.String(16), nullable=False, server_default="active"),
            sa.Column("lineage", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
            sa.Column("created_by", sa.String(36), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.Column("updated_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.UniqueConstraint("id", "tenant_id", "env",
                                name="uq_model_providers_id_tenant_env"),
            sa.UniqueConstraint("tenant_id", "env", "name",
                                name="uq_model_providers_tenant_env_name"),
            sa.CheckConstraint("length(trim(tenant_id)) > 0",
                              name="ck_model_providers_tenant_required"),
            sa.CheckConstraint("length(trim(env)) > 0",
                              name="ck_model_providers_env_required"),
            sa.CheckConstraint("length(trim(name)) > 0",
                              name="ck_model_providers_name_required"),
            sa.CheckConstraint("version >= 1",
                              name="ck_model_providers_version_positive"),
            sa.CheckConstraint("status IN ('active','inactive')",
                              name="ck_model_providers_status"),
        )
        op.create_index("ix_model_providers_tenant_id", "model_providers", ["tenant_id"])
        op.create_index("ix_model_providers_env", "model_providers", ["env"])
        op.create_index("ix_model_providers_tenant_env", "model_providers",
                        ["tenant_id", "env"])

    if not _has("models"):
        op.create_table(
            "models",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("env", sa.String(16), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("model_type", sa.String(24), nullable=False),
            sa.Column("provider_id", sa.String(36), nullable=True),
            sa.Column("description", sa.Text(), nullable=False, server_default=""),
            sa.Column("status", sa.String(16), nullable=False, server_default="active"),
            sa.Column("metadata_json", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
            sa.Column("lineage", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
            sa.Column("created_by", sa.String(36), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.Column("updated_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.ForeignKeyConstraint(
                ["provider_id", "tenant_id", "env"],
                ["model_providers.id", "model_providers.tenant_id",
                 "model_providers.env"], ondelete="RESTRICT"),
            sa.UniqueConstraint("id", "tenant_id", "env",
                                name="uq_models_id_tenant_env"),
            sa.UniqueConstraint("tenant_id", "env", "name",
                                name="uq_models_tenant_env_name"),
            sa.CheckConstraint("length(trim(tenant_id)) > 0",
                              name="ck_models_tenant_required"),
            sa.CheckConstraint("length(trim(env)) > 0",
                              name="ck_models_env_required"),
            sa.CheckConstraint("length(trim(name)) > 0",
                              name="ck_models_name_required"),
            sa.CheckConstraint(
                "model_type IN ('external','open_weight','fine_tuned','distilled',"
                "'reward','embedding','rerank','judge')", name="ck_models_type"),
            sa.CheckConstraint("status IN ('draft','active','retired')",
                              name="ck_models_status"),
            sa.CheckConstraint("version >= 1", name="ck_models_version_positive"),
        )
        for name, columns in (
            ("ix_models_tenant_id", ["tenant_id"]),
            ("ix_models_env", ["env"]),
            ("ix_models_tenant_env_status", ["tenant_id", "env", "status"]),
        ):
            op.create_index(name, "models", columns)

    if not _has("model_versions"):
        op.create_table(
            "model_versions",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("model_id", sa.String(36), nullable=False),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("env", sa.String(16), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False),
            sa.Column("model_ref", sa.String(256), nullable=False),
            sa.Column("status", sa.String(16), nullable=False, server_default="draft"),
            sa.Column("is_routable", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("metadata_json", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
            sa.Column("lineage", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
            sa.Column("created_by", sa.String(36), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.Column("evaluated_at", sa.DateTime(), nullable=True),
            sa.Column("approved_by", sa.String(36), nullable=False, server_default=""),
            sa.Column("approved_at", sa.DateTime(), nullable=True),
            sa.ForeignKeyConstraint(
                ["model_id", "tenant_id", "env"],
                ["models.id", "models.tenant_id", "models.env"], ondelete="CASCADE"),
            sa.UniqueConstraint("id", "tenant_id", "env",
                                name="uq_model_versions_id_tenant_env"),
            sa.UniqueConstraint("model_id", "version",
                                name="uq_model_versions_model_version"),
            sa.CheckConstraint("length(trim(tenant_id)) > 0",
                              name="ck_model_versions_tenant_required"),
            sa.CheckConstraint("length(trim(env)) > 0",
                              name="ck_model_versions_env_required"),
            sa.CheckConstraint("length(trim(model_ref)) > 0",
                              name="ck_model_versions_ref_required"),
            sa.CheckConstraint("version >= 1", name="ck_model_versions_version_positive"),
            sa.CheckConstraint("status IN ('draft','evaluated','approved','retired')",
                              name="ck_model_versions_status"),
        )
        for name, columns in (
            ("ix_model_versions_model_id", ["model_id"]),
            ("ix_model_versions_tenant_id", ["tenant_id"]),
            ("ix_model_versions_env", ["env"]),
            ("ix_model_versions_tenant_env", ["tenant_id", "env"]),
            ("ix_model_versions_routing", ["tenant_id", "env", "is_routable"]),
        ):
            op.create_index(name, "model_versions", columns)

    if not _has("model_artifacts"):
        op.create_table(
            "model_artifacts",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("model_version_id", sa.String(36), nullable=False),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("env", sa.String(16), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("artifact_type", sa.String(32), nullable=False, server_default="weights"),
            sa.Column("artifact_uri", sa.String(512), nullable=False),
            sa.Column("content_hash", sa.String(128), nullable=False),
            sa.Column("size_bytes", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
            sa.Column("metadata_json", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
            sa.Column("lineage", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.ForeignKeyConstraint(
                ["model_version_id", "tenant_id", "env"],
                ["model_versions.id", "model_versions.tenant_id",
                 "model_versions.env"], ondelete="CASCADE"),
            sa.UniqueConstraint("model_version_id", "artifact_uri",
                                name="uq_model_artifacts_version_uri"),
            sa.CheckConstraint("length(trim(tenant_id)) > 0",
                              name="ck_model_artifacts_tenant_required"),
            sa.CheckConstraint("length(trim(env)) > 0",
                              name="ck_model_artifacts_env_required"),
            sa.CheckConstraint("length(trim(artifact_uri)) > 0",
                              name="ck_model_artifacts_uri_required"),
            sa.CheckConstraint("length(trim(content_hash)) > 0",
                              name="ck_model_artifacts_hash_required"),
            sa.CheckConstraint("version >= 1", name="ck_model_artifacts_version_positive"),
            sa.CheckConstraint("size_bytes >= 0", name="ck_model_artifacts_size"),
            sa.CheckConstraint("status IN ('pending','verified','revoked')",
                              name="ck_model_artifacts_status"),
        )
        op.create_index("ix_model_artifacts_model_version_id", "model_artifacts",
                        ["model_version_id"])
        op.create_index("ix_model_artifacts_tenant_id", "model_artifacts", ["tenant_id"])
        op.create_index("ix_model_artifacts_env", "model_artifacts", ["env"])
        op.create_index("ix_model_artifacts_tenant_env", "model_artifacts",
                        ["tenant_id", "env"])

    if not _has("model_capabilities"):
        op.create_table(
            "model_capabilities",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("model_version_id", sa.String(36), nullable=False),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("env", sa.String(16), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("capability", sa.String(64), nullable=False),
            sa.Column("input_schema", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
            sa.Column("output_schema", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
            sa.Column("status", sa.String(16), nullable=False, server_default="active"),
            sa.Column("lineage", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.ForeignKeyConstraint(
                ["model_version_id", "tenant_id", "env"],
                ["model_versions.id", "model_versions.tenant_id",
                 "model_versions.env"], ondelete="CASCADE"),
            sa.UniqueConstraint("model_version_id", "capability",
                                name="uq_model_capabilities_version_capability"),
            sa.CheckConstraint("length(trim(tenant_id)) > 0",
                              name="ck_model_capabilities_tenant_required"),
            sa.CheckConstraint("length(trim(env)) > 0",
                              name="ck_model_capabilities_env_required"),
            sa.CheckConstraint("length(trim(capability)) > 0",
                              name="ck_model_capabilities_capability_required"),
            sa.CheckConstraint("version >= 1",
                              name="ck_model_capabilities_version_positive"),
            sa.CheckConstraint("status IN ('active','deprecated')",
                              name="ck_model_capabilities_status"),
        )
        for name, columns in (
            ("ix_model_capabilities_model_version_id", ["model_version_id"]),
            ("ix_model_capabilities_tenant_id", ["tenant_id"]),
            ("ix_model_capabilities_env", ["env"]),
            ("ix_model_capabilities_tenant_env", ["tenant_id", "env"]),
        ):
            op.create_index(name, "model_capabilities", columns)

    if not _has("model_benchmarks"):
        op.create_table(
            "model_benchmarks",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("model_version_id", sa.String(36), nullable=False),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("env", sa.String(16), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("benchmark_name", sa.String(128), nullable=False),
            sa.Column("metric_name", sa.String(64), nullable=False),
            sa.Column("score", sa.Float(), nullable=False),
            sa.Column("threshold", sa.Float(), nullable=True),
            sa.Column("eval_suite_id", sa.String(36), nullable=False, server_default=""),
            sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
            sa.Column("evidence", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
            sa.Column("lineage", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
            sa.Column("evaluated_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.ForeignKeyConstraint(
                ["model_version_id", "tenant_id", "env"],
                ["model_versions.id", "model_versions.tenant_id",
                 "model_versions.env"], ondelete="CASCADE"),
            sa.UniqueConstraint("model_version_id", "benchmark_name", "metric_name",
                                name="uq_model_benchmarks_version_metric"),
            sa.CheckConstraint("length(trim(tenant_id)) > 0",
                              name="ck_model_benchmarks_tenant_required"),
            sa.CheckConstraint("length(trim(env)) > 0",
                              name="ck_model_benchmarks_env_required"),
            sa.CheckConstraint("length(trim(benchmark_name)) > 0",
                              name="ck_model_benchmarks_name_required"),
            sa.CheckConstraint("length(trim(metric_name)) > 0",
                              name="ck_model_benchmarks_metric_required"),
            sa.CheckConstraint("version >= 1", name="ck_model_benchmarks_version_positive"),
            sa.CheckConstraint("score >= 0", name="ck_model_benchmarks_score"),
            sa.CheckConstraint("status IN ('pending','passed','failed')",
                              name="ck_model_benchmarks_status"),
        )
        for name, columns in (
            ("ix_model_benchmarks_model_version_id", ["model_version_id"]),
            ("ix_model_benchmarks_tenant_id", ["tenant_id"]),
            ("ix_model_benchmarks_env", ["env"]),
            ("ix_model_benchmarks_tenant_env", ["tenant_id", "env"]),
        ):
            op.create_index(name, "model_benchmarks", columns)

    if not _has("model_costs"):
        op.create_table(
            "model_costs",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("model_version_id", sa.String(36), nullable=False),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("env", sa.String(16), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("currency", sa.String(8), nullable=False, server_default="USD"),
            sa.Column("unit", sa.String(32), nullable=False, server_default="1k_tokens"),
            sa.Column("input_cost", sa.Float(), nullable=False, server_default="0"),
            sa.Column("output_cost", sa.Float(), nullable=False, server_default="0"),
            sa.Column("status", sa.String(16), nullable=False, server_default="active"),
            sa.Column("effective_from", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.Column("effective_to", sa.DateTime(), nullable=True),
            sa.Column("lineage", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.ForeignKeyConstraint(
                ["model_version_id", "tenant_id", "env"],
                ["model_versions.id", "model_versions.tenant_id",
                 "model_versions.env"], ondelete="CASCADE"),
            sa.UniqueConstraint("model_version_id", "currency", "unit",
                                name="uq_model_costs_version_currency_unit"),
            sa.CheckConstraint("length(trim(tenant_id)) > 0",
                              name="ck_model_costs_tenant_required"),
            sa.CheckConstraint("length(trim(env)) > 0",
                              name="ck_model_costs_env_required"),
            sa.CheckConstraint("version >= 1", name="ck_model_costs_version_positive"),
            sa.CheckConstraint("input_cost >= 0 AND output_cost >= 0",
                              name="ck_model_costs_nonnegative"),
            sa.CheckConstraint("status IN ('active','expired')",
                              name="ck_model_costs_status"),
        )
        for name, columns in (
            ("ix_model_costs_model_version_id", ["model_version_id"]),
            ("ix_model_costs_tenant_id", ["tenant_id"]),
            ("ix_model_costs_env", ["env"]),
            ("ix_model_costs_tenant_env", ["tenant_id", "env"]),
        ):
            op.create_index(name, "model_costs", columns)

    if not _has("model_deployments"):
        op.create_table(
            "model_deployments",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("model_version_id", sa.String(36), nullable=False),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("env", sa.String(16), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("status", sa.String(16), nullable=False, server_default="registered"),
            sa.Column("endpoint_uri", sa.String(512), nullable=False, server_default=""),
            sa.Column("routing_weight", sa.Float(), nullable=False, server_default="0"),
            sa.Column("canary_percent", sa.Float(), nullable=False, server_default="0"),
            sa.Column("lineage", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
            sa.Column("metadata_json", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
            sa.Column("created_by", sa.String(36), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.Column("updated_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.Column("retired_at", sa.DateTime(), nullable=True),
            sa.ForeignKeyConstraint(
                ["model_version_id", "tenant_id", "env"],
                ["model_versions.id", "model_versions.tenant_id",
                 "model_versions.env"], ondelete="RESTRICT"),
            sa.UniqueConstraint("tenant_id", "env", "name", "version",
                                name="uq_model_deployments_tenant_env_name_version"),
            sa.CheckConstraint("length(trim(tenant_id)) > 0",
                              name="ck_model_deployments_tenant_required"),
            sa.CheckConstraint("length(trim(env)) > 0",
                              name="ck_model_deployments_env_required"),
            sa.CheckConstraint("length(trim(name)) > 0",
                              name="ck_model_deployments_name_required"),
            sa.CheckConstraint("version >= 1",
                              name="ck_model_deployments_version_positive"),
            sa.CheckConstraint(
                "status IN ('registered','evaluated','shadow','canary','serving','retired')",
                name="ck_model_deployments_status"),
            sa.CheckConstraint("routing_weight >= 0 AND routing_weight <= 1",
                              name="ck_model_deployments_routing_weight"),
            sa.CheckConstraint("canary_percent >= 0 AND canary_percent <= 100",
                              name="ck_model_deployments_canary_percent"),
        )
        for name, columns in (
            ("ix_model_deployments_model_version_id", ["model_version_id"]),
            ("ix_model_deployments_tenant_id", ["tenant_id"]),
            ("ix_model_deployments_env", ["env"]),
            ("ix_model_deployments_tenant_env", ["tenant_id", "env"]),
            ("ix_model_deployments_tenant_env_status",
             ["tenant_id", "env", "status"]),
        ):
            op.create_index(name, "model_deployments", columns)

    if bind.dialect.name == "postgresql":
        op.execute(RLS_SQL)


def downgrade() -> None:
    for name in (
        "model_deployments", "model_costs", "model_benchmarks",
        "model_capabilities", "model_artifacts", "model_versions",
        "models", "model_providers",
    ):
        if _has(name):
            op.drop_table(name)
