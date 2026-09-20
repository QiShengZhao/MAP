"""Add marketing audience exclusions, flow eligibility and retry state."""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from thor_platform.db import RLS_SQL


revision: str = "0170"
down_revision: Union[str, None] = "0169"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OWNERSHIP_TABLE = "_alembic_owned_objects_0170"


def _ensure_ownership(bind) -> None:
    if OWNERSHIP_TABLE not in sa.inspect(bind).get_table_names():
        op.create_table(
            OWNERSHIP_TABLE,
            sa.Column("revision", sa.String(16), nullable=False),
            sa.Column("object_type", sa.String(16), nullable=False),
            sa.Column("object_name", sa.String(128), nullable=False),
            sa.PrimaryKeyConstraint("revision", "object_type", "object_name"),
        )


def _record(bind, object_type: str, object_name: str) -> None:
    owned = sa.table(
        OWNERSHIP_TABLE,
        sa.column("revision", sa.String(16)),
        sa.column("object_type", sa.String(16)),
        sa.column("object_name", sa.String(128)),
    )
    bind.execute(owned.insert().values(
        revision=revision, object_type=object_type, object_name=object_name))


def _has_table(bind, table: str) -> bool:
    return sa.inspect(bind).has_table(table)


def _add_column(bind, table: str, column: sa.Column) -> None:
    if not _has_table(bind, table):
        return
    columns = {item["name"] for item in sa.inspect(bind).get_columns(table)}
    if column.name not in columns:
        op.add_column(table, column)
        _record(bind, "column", f"{table}.{column.name}")


def _add_index(bind, table: str, name: str, columns: list[str]) -> None:
    if not _has_table(bind, table):
        return
    indexes = {item["name"] for item in sa.inspect(bind).get_indexes(table)}
    if name not in indexes:
        op.create_index(name, table, columns)
        _record(bind, "index", name)


def upgrade() -> None:
    bind = op.get_bind()
    _ensure_ownership(bind)

    _add_column(bind, "erp_marketing_campaigns", sa.Column(
        "exclude_segment_ids", sa.JSON(), nullable=False,
        server_default=sa.text("'[]'")))

    _add_column(bind, "erp_marketing_flows", sa.Column(
        "profile_rules", sa.JSON(), nullable=False,
        server_default=sa.text("'{}'")))
    _add_column(bind, "erp_marketing_flows", sa.Column(
        "include_segment_id", sa.String(36), nullable=False,
        server_default=""))
    _add_column(bind, "erp_marketing_flows", sa.Column(
        "exclude_segment_ids", sa.JSON(), nullable=False,
        server_default=sa.text("'[]'")))
    _add_column(bind, "erp_marketing_flows", sa.Column(
        "reentry_policy", sa.String(20), nullable=False,
        server_default="always"))
    _add_column(bind, "erp_marketing_flows", sa.Column(
        "reentry_after_hours", sa.Integer(), nullable=False,
        server_default="0"))
    _add_column(bind, "erp_marketing_flows", sa.Column(
        "max_attempts", sa.Integer(), nullable=False,
        server_default="5"))
    _add_column(bind, "erp_marketing_flows", sa.Column(
        "retry_backoff_seconds", sa.Integer(), nullable=False,
        server_default="60"))

    _add_column(bind, "erp_marketing_flow_enrollments", sa.Column(
        "max_attempts", sa.Integer(), nullable=False,
        server_default="5"))
    _add_column(bind, "erp_marketing_flow_enrollments", sa.Column(
        "last_attempt_at", sa.DateTime(), nullable=True))
    _add_column(bind, "erp_marketing_flow_enrollments", sa.Column(
        "failed_at", sa.DateTime(), nullable=True))

    _add_index(bind, "erp_marketing_flows",
               "ix_erp_mkt_flow_tenant_trigger", ["tenant_id", "trigger"])
    _add_index(bind, "erp_marketing_flows",
               "ix_erp_mkt_flow_include_segment",
               ["tenant_id", "include_segment_id"])
    _add_index(bind, "erp_marketing_flow_enrollments",
               "ix_erp_mkt_enrollment_tenant_status_due",
               ["tenant_id", "status", "next_run_at"])
    _add_index(bind, "erp_marketing_flow_enrollments",
               "ix_erp_mkt_enrollment_tenant_flow_contact_created",
               ["tenant_id", "flow_id", "contact_id", "created_at"])
    _add_index(bind, "erp_marketing_events",
               "ix_erp_mkt_event_campaign_type",
               ["tenant_id", "campaign_id", "event_type"])

    # RLS_SQL is idempotent and applies tenant isolation to every tenant-owned
    # marketing table, including the tables altered by this migration.
    if bind.dialect.name == "postgresql":
        op.execute(RLS_SQL)


def downgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind, OWNERSHIP_TABLE):
        return
    owned_table = sa.table(
        OWNERSHIP_TABLE,
        sa.column("revision", sa.String(16)),
        sa.column("object_type", sa.String(16)),
        sa.column("object_name", sa.String(128)),
    )
    owned = set(bind.execute(sa.select(
        owned_table.c.object_type, owned_table.c.object_name).where(
            owned_table.c.revision == revision)).all())

    index_tables = {
        "erp_marketing_flows": {
            "ix_erp_mkt_flow_tenant_trigger",
            "ix_erp_mkt_flow_include_segment",
        },
        "erp_marketing_flow_enrollments": {
            "ix_erp_mkt_enrollment_tenant_status_due",
            "ix_erp_mkt_enrollment_tenant_flow_contact_created",
        },
        "erp_marketing_events": {"ix_erp_mkt_event_campaign_type"},
    }
    for table, names in index_tables.items():
        if not _has_table(bind, table):
            continue
        existing = {item["name"] for item in sa.inspect(bind).get_indexes(table)}
        for name in names:
            if ("index", name) in owned and name in existing:
                op.drop_index(name, table_name=table)

    columns = {
        "erp_marketing_campaigns": ("exclude_segment_ids",),
        "erp_marketing_flows": (
            "profile_rules", "include_segment_id", "exclude_segment_ids",
            "reentry_policy", "reentry_after_hours", "max_attempts",
            "retry_backoff_seconds",
        ),
        "erp_marketing_flow_enrollments": (
            "max_attempts", "last_attempt_at", "failed_at",
        ),
    }
    for table, names in columns.items():
        if not _has_table(bind, table):
            continue
        existing = {item["name"] for item in sa.inspect(bind).get_columns(table)}
        for name in names:
            if ("column", f"{table}.{name}") in owned and name in existing:
                op.drop_column(table, name)

    bind.execute(owned_table.delete().where(owned_table.c.revision == revision))
    if not list(bind.execute(sa.select(owned_table.c.revision).limit(1))):
        op.drop_table(OWNERSHIP_TABLE)
