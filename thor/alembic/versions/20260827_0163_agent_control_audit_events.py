"""3J audited connector/data-source/binding lifecycle receipts.

Audit rows are scoped to the Agent Control Plane and are append-only from the
application service perspective.  They deliberately do not reference mutable
control-plane rows so revocation/deletion history remains available.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0163"
down_revision: Union[str, None] = "0162"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has(name: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(name)


_RLS_SQL = """
DO $$
BEGIN
  IF EXISTS (
    SELECT 1 FROM information_schema.tables
    WHERE table_schema = 'public'
      AND table_name = 'agent_control_audit_events'
      AND table_type = 'BASE TABLE'
  ) THEN
    ALTER TABLE agent_control_audit_events ENABLE ROW LEVEL SECURITY;
    ALTER TABLE agent_control_audit_events FORCE ROW LEVEL SECURITY;
    DROP POLICY IF EXISTS tenant_isolation ON agent_control_audit_events;
    CREATE POLICY tenant_isolation ON agent_control_audit_events USING
      (tenant_id = current_setting('app.tenant_id', true)
       OR current_setting('app.is_service', true) = 'true')
      WITH CHECK
      (tenant_id = current_setting('app.tenant_id', true)
       OR current_setting('app.is_service', true) = 'true');
  END IF;
END $$;
"""


def upgrade() -> None:
    if not _has("agent_control_audit_events"):
        op.create_table(
            "agent_control_audit_events",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("action", sa.String(128), nullable=False),
            sa.Column("entity_type", sa.String(64), nullable=False),
            sa.Column("entity_id", sa.String(128), nullable=False),
            sa.Column("tenant_id", sa.String(128), nullable=False),
            sa.Column("env", sa.String(8), nullable=False),
            sa.Column("version", sa.String(64), nullable=False),
            sa.Column("actor_id", sa.String(128), nullable=False,
                      server_default=""),
            sa.Column("idempotency_key", sa.String(255), nullable=False,
                      server_default=""),
            sa.Column("secret_ref_present", sa.Boolean(), nullable=False,
                      server_default=sa.false()),
            sa.Column("details", sa.JSON(), nullable=False,
                      server_default=sa.text("'{}'")),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.UniqueConstraint("id", "tenant_id", "env",
                                name="uq_ac_audit_id_scope"),
            sa.CheckConstraint("length(trim(tenant_id)) > 0",
                               name="ck_ac_audit_tenant_required"),
            sa.CheckConstraint("length(trim(action)) > 0",
                               name="ck_ac_audit_action_required"),
            sa.CheckConstraint("length(trim(entity_type)) > 0",
                               name="ck_ac_audit_entity_type_required"),
            sa.CheckConstraint("length(trim(entity_id)) > 0",
                               name="ck_ac_audit_entity_id_required"),
            sa.CheckConstraint("env IN ('sim','prod')",
                               name="ck_ac_audit_env"),
            sa.CheckConstraint("length(trim(version)) > 0",
                               name="ck_ac_audit_version_required"),
        )
        op.create_index(
            "ix_ac_audit_tenant_env_created", "agent_control_audit_events",
            ["tenant_id", "env", "created_at"])
        op.create_index(
            "ix_ac_audit_entity_scope", "agent_control_audit_events",
            ["tenant_id", "env", "entity_type", "entity_id"])

    if op.get_bind().dialect.name == "postgresql":
        op.execute(_RLS_SQL)


def downgrade() -> None:
    if _has("agent_control_audit_events"):
        op.drop_table("agent_control_audit_events")
