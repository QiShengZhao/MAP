"""3D0/3D1 Experiment Service tables and permanent traffic holdout."""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect, text

from thor_platform.db import RLS_SQL

revision: str = "0127"
down_revision: Union[str, None] = "0126"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has(name: str) -> bool:
    return inspect(op.get_bind()).has_table(name)


def upgrade() -> None:
    if not _has("experiments"):
        op.create_table(
            "experiments",
            sa.Column("id", sa.String(36), nullable=False),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("domain", sa.String(64), nullable=False),
            sa.Column("env", sa.String(16), nullable=False),
            sa.Column("unit_type", sa.String(64), nullable=False),
            sa.Column("playbook_id", sa.String(200), nullable=False, server_default=""),
            sa.Column("candidate_id", sa.String(36), nullable=True),
            sa.Column("mode", sa.String(32), nullable=False, server_default="ab"),
            sa.Column("status", sa.String(24), nullable=False, server_default="draft"),
            sa.Column("metrics", sa.JSON(), nullable=False, server_default=sa.text("'[]'")),
            sa.Column("traffic_policy", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
            sa.Column("observation_window", sa.String(32), nullable=False, server_default="7d"),
            sa.Column("result", sa.JSON(), nullable=True),
            sa.Column("created_by", sa.String(36), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.Column("started_at", sa.DateTime(), nullable=True),
            sa.Column("stopped_at", sa.DateTime(), nullable=True),
            sa.PrimaryKeyConstraint("id"),
            sa.CheckConstraint("length(trim(env)) > 0", name="ck_experiments_env_required"),
            sa.CheckConstraint("length(trim(unit_type)) > 0", name="ck_experiments_unit_required"),
            sa.UniqueConstraint("tenant_id", "name", "env", name="uq_experiments_tenant_name_env"),
        )
        op.create_index("ix_experiments_tenant_id", "experiments", ["tenant_id"])
        op.create_index("ix_experiments_env", "experiments", ["env"])
        op.create_index("ix_experiments_status", "experiments", ["status"])
        op.create_index("ix_experiments_tenant_env_status", "experiments", ["tenant_id", "env", "status"])

    if not _has("experiment_variants"):
        op.create_table(
            "experiment_variants",
            sa.Column("id", sa.String(36), nullable=False),
            sa.Column("experiment_id", sa.String(36), nullable=False),
            sa.Column("key", sa.String(64), nullable=False),
            sa.Column("candidate_id", sa.String(36), nullable=True),
            sa.Column("is_control", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("allocation", sa.Float(), nullable=False, server_default="0.5"),
            sa.Column("payload", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.PrimaryKeyConstraint("id"),
            sa.CheckConstraint("allocation > 0 AND allocation <= 1", name="ck_experiment_variants_allocation"),
            sa.UniqueConstraint("experiment_id", "key", name="uq_experiment_variants_experiment_key"),
        )
        op.create_index("ix_experiment_variants_experiment_id", "experiment_variants", ["experiment_id"])
        op.create_index("ix_experiment_variants_candidate_id", "experiment_variants", ["candidate_id"])

    if not _has("experiment_assignments"):
        op.create_table(
            "experiment_assignments",
            sa.Column("id", sa.String(36), nullable=False),
            sa.Column("experiment_id", sa.String(36), nullable=False),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("env", sa.String(16), nullable=False),
            sa.Column("unit_type", sa.String(64), nullable=False),
            sa.Column("unit_key", sa.String(255), nullable=False),
            sa.Column("variant_key", sa.String(64), nullable=False),
            sa.Column("assignment_hash", sa.String(64), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("experiment_id", "tenant_id", "unit_type", "unit_key",
                                name="uq_experiment_assignments_unit"),
        )
        op.create_index("ix_experiment_assignments_experiment_id", "experiment_assignments", ["experiment_id"])
        op.create_index("ix_experiment_assignments_tenant_id", "experiment_assignments", ["tenant_id"])
        op.create_index("ix_experiment_assignments_env", "experiment_assignments", ["env"])
        op.create_index("ix_experiment_assignments_tenant_unit", "experiment_assignments", ["tenant_id", "unit_type", "unit_key"])

    if not _has("experiment_guardrail_metrics"):
        op.create_table(
            "experiment_guardrail_metrics",
            sa.Column("id", sa.String(36), nullable=False),
            sa.Column("experiment_id", sa.String(36), nullable=False),
            sa.Column("metric_name", sa.String(128), nullable=False),
            sa.Column("healthy_direction", sa.String(8), nullable=False),
            sa.Column("max_degradation", sa.Float(), nullable=False, server_default="0"),
            sa.Column("observation_window", sa.String(32), nullable=False, server_default="7d"),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("experiment_id", "metric_name", name="uq_experiment_guardrail_metric"),
        )
        op.create_index("ix_experiment_guardrail_metrics_experiment_id", "experiment_guardrail_metrics", ["experiment_id"])

    if not _has("experiment_stop_conditions"):
        op.create_table(
            "experiment_stop_conditions",
            sa.Column("id", sa.String(36), nullable=False),
            sa.Column("experiment_id", sa.String(36), nullable=False),
            sa.Column("condition_type", sa.String(64), nullable=False),
            sa.Column("config", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
            sa.Column("consecutive_windows", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("status", sa.String(24), nullable=False, server_default="armed"),
            sa.Column("triggered_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_experiment_stop_conditions_experiment_id", "experiment_stop_conditions", ["experiment_id"])

    if not _has("experiment_holdout_members"):
        op.create_table(
            "experiment_holdout_members",
            sa.Column("id", sa.String(36), nullable=False),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("env", sa.String(16), nullable=False),
            sa.Column("unit_type", sa.String(64), nullable=False),
            sa.Column("unit_key", sa.String(255), nullable=False),
            sa.Column("ratio", sa.Float(), nullable=False, server_default="0.1"),
            sa.Column("reason", sa.Text(), nullable=False, server_default="permanent_holdout"),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("tenant_id", "env", "unit_type", "unit_key",
                                name="uq_experiment_holdout_member"),
        )
        op.create_index("ix_experiment_holdout_members_tenant_id", "experiment_holdout_members", ["tenant_id"])
        op.create_index("ix_experiment_holdout_members_env", "experiment_holdout_members", ["env"])
        op.create_index("ix_experiment_holdout_tenant_unit", "experiment_holdout_members", ["tenant_id", "unit_type", "unit_key"])

    # Holdout is tenant-scoped protected traffic.  PostgreSQL service access
    # is the only bypass, matching the platform tables' existing RLS policy;
    # RSI/user paths never receive that service context.
    if op.get_bind().dialect.name == "postgresql":
        op.execute(text(RLS_SQL))


def downgrade() -> None:
    for name in ("experiment_holdout_members", "experiment_stop_conditions",
                 "experiment_guardrail_metrics", "experiment_assignments",
                 "experiment_variants", "experiments"):
        if _has(name):
            op.drop_table(name)
