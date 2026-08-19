"""3D2 shadow evidence and Metric Registry experiment reports."""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect


revision: str = "0128"
down_revision: Union[str, None] = "0127"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has(name: str) -> bool:
    return inspect(op.get_bind()).has_table(name)


def upgrade() -> None:
    if not _has("experiment_shadow_decisions"):
        op.create_table(
            "experiment_shadow_decisions",
            sa.Column("id", sa.String(36), nullable=False),
            sa.Column("experiment_id", sa.String(36), nullable=False),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("env", sa.String(16), nullable=False),
            sa.Column("unit_id", sa.String(255), nullable=False),
            sa.Column("candidate_id", sa.String(36), nullable=False),
            sa.Column("production_variant", sa.String(64), nullable=False),
            sa.Column("shadow_variant", sa.String(64), nullable=False),
            sa.Column("production_decision", sa.JSON(), nullable=False),
            sa.Column("shadow_decision", sa.JSON(), nullable=False),
            sa.Column("decision_match", sa.Boolean(), nullable=False),
            sa.Column("production_outcome", sa.Float(), nullable=True),
            sa.Column("counterfactual_outcome", sa.Float(), nullable=True),
            sa.Column("observed_at", sa.DateTime(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.PrimaryKeyConstraint("id"),
            sa.CheckConstraint("length(trim(env)) > 0",
                              name="ck_shadow_decisions_env_required"),
            sa.UniqueConstraint("experiment_id", "tenant_id", "unit_id",
                                "observed_at",
                                name="uq_shadow_decision_unit_window"),
        )
        for name, cols in (
            ("ix_experiment_shadow_decisions_experiment_id", ["experiment_id"]),
            ("ix_experiment_shadow_decisions_tenant_id", ["tenant_id"]),
            ("ix_experiment_shadow_decisions_env", ["env"]),
            ("ix_experiment_shadow_decisions_candidate_id", ["candidate_id"]),
            ("ix_experiment_shadow_decisions_observed_at", ["observed_at"]),
            ("ix_shadow_decisions_experiment_window", ["experiment_id", "env", "observed_at"]),
            ("ix_shadow_decisions_tenant_window", ["tenant_id", "env", "observed_at"]),
        ):
            op.create_index(name, "experiment_shadow_decisions", cols)

    if not _has("experiment_reports"):
        op.create_table(
            "experiment_reports",
            sa.Column("id", sa.String(36), nullable=False),
            sa.Column("experiment_id", sa.String(36), nullable=False),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("metric_name", sa.String(128), nullable=False),
            sa.Column("metric_source", sa.String(200), nullable=False),
            sa.Column("metric_version", sa.Integer(), nullable=True),
            sa.Column("env", sa.String(16), nullable=False),
            sa.Column("status", sa.String(32), nullable=False),
            sa.Column("control_n", sa.Integer(), nullable=False),
            sa.Column("variant_n", sa.Integer(), nullable=False),
            sa.Column("control_mean", sa.Float(), nullable=True),
            sa.Column("variant_mean", sa.Float(), nullable=True),
            sa.Column("uplift", sa.Float(), nullable=True),
            sa.Column("p_value", sa.Float(), nullable=True),
            sa.Column("significant", sa.Boolean(), nullable=False),
            sa.Column("guardrails_passed", sa.Boolean(), nullable=False),
            sa.Column("eligible_for_promotion", sa.Boolean(), nullable=False),
            sa.Column("guardrails", sa.JSON(), nullable=False,
                      server_default=sa.text("'[]'")),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.PrimaryKeyConstraint("id"),
            sa.CheckConstraint("length(trim(env)) > 0",
                              name="ck_experiment_reports_env_required"),
        )
        for name, cols in (
            ("ix_experiment_reports_experiment_id", ["experiment_id"]),
            ("ix_experiment_reports_tenant_id", ["tenant_id"]),
            ("ix_experiment_reports_env", ["env"]),
            ("ix_experiment_reports_experiment_metric", ["experiment_id", "metric_name"]),
            ("ix_experiment_reports_tenant_env", ["tenant_id", "env"]),
        ):
            op.create_index(name, "experiment_reports", cols)


def downgrade() -> None:
    for name in ("experiment_reports", "experiment_shadow_decisions"):
        if _has(name):
            op.drop_table(name)

