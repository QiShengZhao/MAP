"""Add the PLATFORM-owned governed model-route serving authority."""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from thor_platform.db import RLS_SQL


revision: str = "0173"
down_revision: Union[str, None] = "0172"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OWNERSHIP_TABLE = "_alembic_owned_objects_0173"
TABLE = "model_route_policies"


def _has(bind, table: str) -> bool:
    return sa.inspect(bind).has_table(table)


def upgrade() -> None:
    bind = op.get_bind()
    if not _has(bind, OWNERSHIP_TABLE):
        op.create_table(
            OWNERSHIP_TABLE,
            sa.Column("revision", sa.String(16), nullable=False),
            sa.Column("object_type", sa.String(16), nullable=False),
            sa.Column("object_name", sa.String(128), nullable=False),
            sa.PrimaryKeyConstraint("revision", "object_type", "object_name"),
        )
    if not _has(bind, TABLE):
        op.create_table(
            TABLE,
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("env", sa.String(16), nullable=False),
            sa.Column("target", sa.String(200), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False),
            sa.Column("status", sa.String(16), nullable=False,
                      server_default="active"),
            sa.Column("operation", sa.String(16), nullable=False,
                      server_default="apply"),
            sa.Column("weights", sa.JSON(), nullable=False,
                      server_default=sa.text("'{}'")),
            sa.Column("idempotency_key", sa.String(64), nullable=False),
            sa.Column("source_job_id", sa.String(64), nullable=False,
                      server_default=""),
            sa.Column("source_candidate_key", sa.String(200), nullable=False,
                      server_default=""),
            sa.Column("previous_policy_id", sa.String(36), nullable=True),
            sa.Column("lineage", sa.JSON(), nullable=False,
                      server_default=sa.text("'{}'")),
            sa.Column("created_by", sa.String(200), nullable=False,
                      server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.Column("updated_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.ForeignKeyConstraint(
                ["previous_policy_id", "tenant_id", "env"],
                [f"{TABLE}.id", f"{TABLE}.tenant_id", f"{TABLE}.env"],
                ondelete="RESTRICT"),
            sa.UniqueConstraint("id", "tenant_id", "env",
                                name="uq_model_route_policies_id_tenant_env"),
            sa.UniqueConstraint("tenant_id", "env", "target", "version",
                                name="uq_model_route_policies_scope_version"),
            sa.UniqueConstraint("tenant_id", "env", "idempotency_key",
                                name="uq_model_route_policies_idempotency"),
            sa.CheckConstraint("length(trim(tenant_id)) > 0",
                               name="ck_model_route_policies_tenant_required"),
            sa.CheckConstraint("length(trim(env)) > 0",
                               name="ck_model_route_policies_env_required"),
            sa.CheckConstraint("length(trim(target)) > 0",
                               name="ck_model_route_policies_target_required"),
            sa.CheckConstraint("length(trim(idempotency_key)) > 0",
                               name="ck_model_route_policies_idempotency_required"),
            sa.CheckConstraint("version >= 1",
                               name="ck_model_route_policies_version_positive"),
            sa.CheckConstraint("status IN ('active','superseded')",
                               name="ck_model_route_policies_status"),
            sa.CheckConstraint("operation IN ('apply','rollback')",
                               name="ck_model_route_policies_operation"),
        )
        for name, columns in (
            ("ix_model_route_policies_tenant_id", ["tenant_id"]),
            ("ix_model_route_policies_env", ["env"]),
            ("ix_model_route_policies_scope", ["tenant_id", "env", "target"]),
        ):
            op.create_index(name, TABLE, columns)
        op.create_index(
            "uq_model_route_policies_active_scope", TABLE,
            ["tenant_id", "env", "target"], unique=True,
            postgresql_where=sa.text("status = 'active'"),
            sqlite_where=sa.text("status = 'active'"),
        )
        owned = sa.table(
            OWNERSHIP_TABLE,
            sa.column("revision", sa.String(16)),
            sa.column("object_type", sa.String(16)),
            sa.column("object_name", sa.String(128)),
        )
        bind.execute(owned.insert().values(
            revision=revision, object_type="table", object_name=TABLE))
    if bind.dialect.name == "postgresql":
        op.execute(sa.text("""
            CREATE OR REPLACE FUNCTION reject_model_route_policy_rewrite()
            RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
              IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'model route policy history cannot be deleted';
              END IF;
              IF NEW.tenant_id IS DISTINCT FROM OLD.tenant_id OR
                 NEW.env IS DISTINCT FROM OLD.env OR
                 NEW.target IS DISTINCT FROM OLD.target OR
                 NEW.version IS DISTINCT FROM OLD.version OR
                 NEW.operation IS DISTINCT FROM OLD.operation OR
                 NEW.weights::jsonb IS DISTINCT FROM OLD.weights::jsonb OR
                 NEW.idempotency_key IS DISTINCT FROM OLD.idempotency_key OR
                 NEW.source_job_id IS DISTINCT FROM OLD.source_job_id OR
                 NEW.source_candidate_key IS DISTINCT FROM OLD.source_candidate_key OR
                 NEW.previous_policy_id IS DISTINCT FROM OLD.previous_policy_id OR
                 NEW.lineage::jsonb IS DISTINCT FROM OLD.lineage::jsonb OR
                 NEW.created_by IS DISTINCT FROM OLD.created_by OR
                 NEW.created_at IS DISTINCT FROM OLD.created_at OR
                 OLD.status <> 'active' OR NEW.status <> 'superseded' THEN
                RAISE EXCEPTION 'model route policy history is immutable';
              END IF;
              RETURN NEW;
            END;
            $$
        """))
        op.execute(sa.text(
            f"DROP TRIGGER IF EXISTS model_route_policy_immutable ON {TABLE}"))
        op.execute(sa.text(
            f"CREATE TRIGGER model_route_policy_immutable "
            f"BEFORE UPDATE OR DELETE ON {TABLE} FOR EACH ROW "
            "EXECUTE FUNCTION reject_model_route_policy_rewrite()"))
        op.execute(RLS_SQL)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql" and _has(bind, TABLE):
        op.execute(sa.text(
            f"DROP TRIGGER IF EXISTS model_route_policy_immutable ON {TABLE}"))
        op.execute(sa.text(
            "DROP FUNCTION IF EXISTS reject_model_route_policy_rewrite()"))
    if not _has(bind, OWNERSHIP_TABLE):
        return
    owned = sa.table(
        OWNERSHIP_TABLE,
        sa.column("revision", sa.String(16)),
        sa.column("object_type", sa.String(16)),
        sa.column("object_name", sa.String(128)),
    )
    created = bind.execute(sa.select(owned.c.object_name).where(
        owned.c.revision == revision,
        owned.c.object_type == "table",
        owned.c.object_name == TABLE,
    )).scalar_one_or_none()
    if created and _has(bind, TABLE):
        op.drop_table(TABLE)
    bind.execute(owned.delete().where(owned.c.revision == revision))
    if not list(bind.execute(sa.select(owned.c.revision).limit(1))):
        op.drop_table(OWNERSHIP_TABLE)
