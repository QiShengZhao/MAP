"""3E4-1 Training metadata authority and adapter-facing reproducibility fields."""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from thor_platform.db import RLS_SQL


revision: str = "0148"
down_revision: Union[str, None] = "0147"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has(name: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(name)


def _json_default() -> sa.TextClause:
    return sa.text("'{}'")


def upgrade() -> None:
    # Config is created first because jobs and runs scope their FK to it.
    if not _has("training_configs"):
        op.create_table(
            "training_configs",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("env", sa.String(8), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("config", sa.JSON(), nullable=False, server_default=_json_default()),
            sa.Column("seed", sa.Integer(), nullable=False),
            sa.Column("code_version", sa.String(256), nullable=False),
            sa.Column("secret_ref", sa.String(512), nullable=False, server_default=""),
            sa.Column("lineage", sa.JSON(), nullable=False, server_default=_json_default()),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.UniqueConstraint("id", "tenant_id", "env",
                                name="uq_training_configs_id_tenant_env"),
            sa.UniqueConstraint("tenant_id", "env", "name", "version",
                                name="uq_training_configs_tenant_env_name_version"),
            sa.CheckConstraint("length(trim(tenant_id)) > 0",
                               name="ck_training_configs_tenant_required"),
            sa.CheckConstraint("env IN ('sim','prod')",
                               name="ck_training_configs_env"),
            sa.CheckConstraint("version >= 1", name="ck_training_configs_version"),
            sa.CheckConstraint("seed >= 0", name="ck_training_configs_seed"),
        )
        for name, cols in (("tenant_id", ["tenant_id"]),
                           ("env", ["env"]),
                           ("tenant_env", ["tenant_id", "env"])):
            op.create_index(f"ix_training_configs_{name}", "training_configs", cols)

    if not _has("training_jobs"):
        op.create_table(
            "training_jobs",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("env", sa.String(8), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("trigger", sa.String(24), nullable=False, server_default="manual"),
            sa.Column("status", sa.String(16), nullable=False, server_default="queued"),
            sa.Column("base_model", sa.String(256), nullable=False),
            sa.Column("dataset_version_id", sa.String(36), nullable=False),
            sa.Column("config_id", sa.String(36), nullable=False),
            sa.Column("seed", sa.Integer(), nullable=False),
            sa.Column("checkpoint_id", sa.String(36), nullable=False, server_default=""),
            sa.Column("code_version", sa.String(256), nullable=False),
            sa.Column("secret_ref", sa.String(512), nullable=False, server_default=""),
            sa.Column("lineage", sa.JSON(), nullable=False, server_default=_json_default()),
            sa.Column("metadata_json", sa.JSON(), nullable=False, server_default=_json_default()),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.Column("updated_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.ForeignKeyConstraint(["dataset_version_id"], ["dataset_versions.id"],
                                    ondelete="RESTRICT"),
            sa.ForeignKeyConstraint(
                ["config_id", "tenant_id", "env"],
                ["training_configs.id", "training_configs.tenant_id",
                 "training_configs.env"], ondelete="RESTRICT"),
            sa.UniqueConstraint("id", "tenant_id", "env",
                                name="uq_training_jobs_id_tenant_env"),
            sa.UniqueConstraint("tenant_id", "env", "name", "version",
                                name="uq_training_jobs_tenant_env_name_version"),
            sa.CheckConstraint("length(trim(tenant_id)) > 0",
                               name="ck_training_jobs_tenant_required"),
            sa.CheckConstraint("env IN ('sim','prod')", name="ck_training_jobs_env"),
            sa.CheckConstraint("version >= 1", name="ck_training_jobs_version"),
            sa.CheckConstraint(
                "trigger IN ('manual','scheduled','threshold','drift','performance',"
                "'evaluation','experiment')",
                name="ck_training_jobs_trigger"),
            sa.CheckConstraint(
                "status IN ('queued','running','succeeded','failed','cancelled')",
                name="ck_training_jobs_status"),
            sa.CheckConstraint("seed >= 0", name="ck_training_jobs_seed"),
        )
        for name, cols in (("tenant_id", ["tenant_id"]),
                           ("env", ["env"]),
                           ("dataset_version_id", ["dataset_version_id"]),
                           ("config_id", ["config_id"]),
                           ("tenant_env_status", ["tenant_id", "env", "status"])):
            op.create_index(f"ix_training_jobs_{name}", "training_jobs", cols)

    if not _has("training_datasets"):
        op.create_table(
            "training_datasets",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("env", sa.String(8), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("dataset_version_id", sa.String(36), nullable=False),
            sa.Column("split", sa.String(16), nullable=False, server_default="train"),
            sa.Column("sample_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("content_hash", sa.String(128), nullable=False),
            sa.Column("manifest_uri", sa.String(512), nullable=False, server_default=""),
            sa.Column("lineage", sa.JSON(), nullable=False, server_default=_json_default()),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.ForeignKeyConstraint(["dataset_version_id"], ["dataset_versions.id"],
                                    ondelete="RESTRICT"),
            sa.UniqueConstraint("tenant_id", "env", "dataset_version_id", "split", "version",
                                name="uq_training_datasets_scope_dataset_split_version"),
            sa.CheckConstraint("length(trim(tenant_id)) > 0",
                               name="ck_training_datasets_tenant_required"),
            sa.CheckConstraint("env IN ('sim','prod')", name="ck_training_datasets_env"),
            sa.CheckConstraint("version >= 1", name="ck_training_datasets_version"),
            sa.CheckConstraint("split IN ('train','eval','test','validation','held_out')",
                               name="ck_training_datasets_split"),
            sa.CheckConstraint("sample_count >= 0", name="ck_training_datasets_count"),
        )
        for name, cols in (("tenant_id", ["tenant_id"]),
                           ("env", ["env"]),
                           ("tenant_env", ["tenant_id", "env"])):
            op.create_index(f"ix_training_datasets_{name}", "training_datasets", cols)

    if not _has("training_runs"):
        op.create_table(
            "training_runs",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("training_job_id", sa.String(36), nullable=False),
            sa.Column("training_config_id", sa.String(36), nullable=False),
            sa.Column("model_version_id", sa.String(36), nullable=True),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("env", sa.String(8), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("base_model", sa.String(256), nullable=False),
            sa.Column("dataset_version_id", sa.String(36), nullable=False),
            sa.Column("seed", sa.Integer(), nullable=False),
            sa.Column("checkpoint_id", sa.String(36), nullable=False, server_default=""),
            sa.Column("metrics", sa.JSON(), nullable=False, server_default=_json_default()),
            sa.Column("code_version", sa.String(256), nullable=False),
            sa.Column("status", sa.String(16), nullable=False, server_default="queued"),
            sa.Column("lineage", sa.JSON(), nullable=False, server_default=_json_default()),
            sa.Column("started_at", sa.DateTime(), nullable=True),
            sa.Column("finished_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.ForeignKeyConstraint(
                ["model_version_id", "tenant_id", "env"],
                ["model_versions.id", "model_versions.tenant_id", "model_versions.env"],
                ondelete="SET NULL"),
            sa.ForeignKeyConstraint(
                ["training_job_id", "tenant_id", "env"],
                ["training_jobs.id", "training_jobs.tenant_id", "training_jobs.env"],
                ondelete="CASCADE"),
            sa.ForeignKeyConstraint(
                ["training_config_id", "tenant_id", "env"],
                ["training_configs.id", "training_configs.tenant_id", "training_configs.env"],
                ondelete="RESTRICT"),
            sa.UniqueConstraint("id", "tenant_id", "env",
                                name="uq_training_runs_id_tenant_env"),
            sa.UniqueConstraint("training_job_id", "version",
                                name="uq_training_runs_job_version"),
            sa.CheckConstraint("length(trim(tenant_id)) > 0",
                               name="ck_training_runs_tenant_required"),
            sa.CheckConstraint("env IN ('sim','prod')", name="ck_training_runs_env"),
            sa.CheckConstraint("version >= 1", name="ck_training_runs_version"),
            sa.CheckConstraint("seed >= 0", name="ck_training_runs_seed"),
            sa.CheckConstraint(
                "status IN ('queued','running','succeeded','failed','cancelled')",
                name="ck_training_runs_status"),
        )
        for name, cols in (("training_job_id", ["training_job_id"]),
                           ("training_config_id", ["training_config_id"]),
                           ("model_version_id", ["model_version_id"]),
                           ("tenant_id", ["tenant_id"]),
                           ("env", ["env"]),
                           ("tenant_env_status", ["tenant_id", "env", "status"])):
            op.create_index(f"ix_training_runs_{name}", "training_runs", cols)

    _create_run_child_tables()
    if op.get_bind().dialect.name == "postgresql":
        op.execute(RLS_SQL)


def _create_run_child_tables() -> None:
    if not _has("training_checkpoints"):
        op.create_table(
            "training_checkpoints",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("training_run_id", sa.String(36), nullable=False),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("env", sa.String(8), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("step", sa.Integer(), nullable=False),
            sa.Column("artifact_uri", sa.String(512), nullable=False),
            sa.Column("content_hash", sa.String(128), nullable=False),
            sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
            sa.Column("metrics", sa.JSON(), nullable=False, server_default=_json_default()),
            sa.Column("lineage", sa.JSON(), nullable=False, server_default=_json_default()),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.ForeignKeyConstraint(
                ["training_run_id", "tenant_id", "env"],
                ["training_runs.id", "training_runs.tenant_id", "training_runs.env"],
                ondelete="CASCADE"),
            sa.UniqueConstraint("training_run_id", "step", "version",
                                name="uq_training_checkpoints_run_step_version"),
            sa.CheckConstraint("length(trim(tenant_id)) > 0",
                               name="ck_training_checkpoints_tenant_required"),
            sa.CheckConstraint("env IN ('sim','prod')",
                               name="ck_training_checkpoints_env"),
            sa.CheckConstraint("version >= 1", name="ck_training_checkpoints_version"),
            sa.CheckConstraint("step >= 0", name="ck_training_checkpoints_step"),
            sa.CheckConstraint("status IN ('pending','verified','revoked')",
                               name="ck_training_checkpoints_status"),
        )
        for name, cols in (("training_run_id", ["training_run_id"]),
                           ("tenant_id", ["tenant_id"]), ("env", ["env"]),
                           ("tenant_env", ["tenant_id", "env"])):
            op.create_index(f"ix_training_checkpoints_{name}", "training_checkpoints", cols)

    if not _has("training_metrics"):
        op.create_table(
            "training_metrics",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("training_run_id", sa.String(36), nullable=False),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("env", sa.String(8), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("value", sa.Float(), nullable=False),
            sa.Column("step", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("metric_json", sa.JSON(), nullable=False, server_default=_json_default()),
            sa.Column("lineage", sa.JSON(), nullable=False, server_default=_json_default()),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.ForeignKeyConstraint(
                ["training_run_id", "tenant_id", "env"],
                ["training_runs.id", "training_runs.tenant_id", "training_runs.env"],
                ondelete="CASCADE"),
            sa.UniqueConstraint("training_run_id", "name", "step", "version",
                                name="uq_training_metrics_run_name_step_version"),
            sa.CheckConstraint("length(trim(tenant_id)) > 0",
                               name="ck_training_metrics_tenant_required"),
            sa.CheckConstraint("env IN ('sim','prod')", name="ck_training_metrics_env"),
            sa.CheckConstraint("version >= 1", name="ck_training_metrics_version"),
            sa.CheckConstraint("step >= 0", name="ck_training_metrics_step"),
        )
        for name, cols in (("training_run_id", ["training_run_id"]),
                           ("tenant_id", ["tenant_id"]), ("env", ["env"]),
                           ("tenant_env", ["tenant_id", "env"])):
            op.create_index(f"ix_training_metrics_{name}", "training_metrics", cols)

    if not _has("training_artifacts"):
        op.create_table(
            "training_artifacts",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("training_run_id", sa.String(36), nullable=False),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("env", sa.String(8), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("artifact_type", sa.String(32), nullable=False, server_default="weights"),
            sa.Column("artifact_uri", sa.String(512), nullable=False),
            sa.Column("content_hash", sa.String(128), nullable=False),
            sa.Column("size_bytes", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
            sa.Column("metadata_json", sa.JSON(), nullable=False, server_default=_json_default()),
            sa.Column("lineage", sa.JSON(), nullable=False, server_default=_json_default()),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.ForeignKeyConstraint(
                ["training_run_id", "tenant_id", "env"],
                ["training_runs.id", "training_runs.tenant_id", "training_runs.env"],
                ondelete="CASCADE"),
            sa.UniqueConstraint("training_run_id", "artifact_uri", "version",
                                name="uq_training_artifacts_run_uri_version"),
            sa.CheckConstraint("length(trim(tenant_id)) > 0",
                               name="ck_training_artifacts_tenant_required"),
            sa.CheckConstraint("env IN ('sim','prod')", name="ck_training_artifacts_env"),
            sa.CheckConstraint("version >= 1", name="ck_training_artifacts_version"),
            sa.CheckConstraint("length(trim(artifact_uri)) > 0",
                               name="ck_training_artifacts_uri"),
            sa.CheckConstraint("length(trim(content_hash)) > 0",
                               name="ck_training_artifacts_hash"),
            sa.CheckConstraint("size_bytes >= 0", name="ck_training_artifacts_size"),
            sa.CheckConstraint("status IN ('pending','verified','revoked')",
                               name="ck_training_artifacts_status"),
        )
        for name, cols in (("training_run_id", ["training_run_id"]),
                           ("tenant_id", ["tenant_id"]), ("env", ["env"]),
                           ("tenant_env", ["tenant_id", "env"])):
            op.create_index(f"ix_training_artifacts_{name}", "training_artifacts", cols)


def downgrade() -> None:
    for name in ("training_artifacts", "training_metrics", "training_checkpoints",
                 "training_runs", "training_datasets", "training_jobs",
                 "training_configs"):
        if _has(name):
            op.drop_table(name)
