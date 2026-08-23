"""3J0-4 Agent Control Plane authority in the AGENT_CONTROL logical DB."""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa



# This migration may run against a shared fallback database during local or
# staged deployment.  Keep the RLS scope explicit: the platform-wide RLS
# helper must not rewrite policies on unrelated tenant tables here.
_AGENT_CONTROL_RLS_SQL = """
DO $$
DECLARE target_table text;
BEGIN
  FOREACH target_table IN ARRAY ARRAY[
    'agent_control_applications', 'agent_control_capabilities',
    'agent_control_connectors', 'agent_control_data_sources',
    'agent_control_access_policies', 'agent_control_bindings'
  ] LOOP
    IF EXISTS (
      SELECT 1 FROM information_schema.tables
      WHERE table_schema = 'public'
        AND table_name = target_table
        AND table_type = 'BASE TABLE'
    ) THEN
      EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', target_table);
      EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', target_table);
      EXECUTE format('DROP POLICY IF EXISTS tenant_isolation ON %I', target_table);
      EXECUTE format(
        'CREATE POLICY tenant_isolation ON %I USING '
        '(tenant_id = current_setting(''app.tenant_id'', true) '
        ' OR current_setting(''app.is_service'', true) = ''true'') '
        'WITH CHECK (tenant_id = current_setting(''app.tenant_id'', true) '
        ' OR current_setting(''app.is_service'', true) = ''true'')',
        target_table);
    END IF;
  END LOOP;
END $$;
"""


revision: str = "0149"
down_revision: Union[str, None] = "0148"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has(name: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(name)


def _json_default() -> sa.TextClause:
    return sa.text("'{}'")


def _list_default() -> sa.TextClause:
    return sa.text("'[]'")


def _create_indexes(table: str, columns: tuple[tuple[str, list[str]], ...]) -> None:
    for name, cols in columns:
        op.create_index(f"ix_{table}_{name}", table, cols)


def upgrade() -> None:
    if not _has("agent_control_applications"):
        op.create_table(
            "agent_control_applications",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("application_id", sa.String(128), nullable=False),
            sa.Column("tenant_id", sa.String(128), nullable=False),
            sa.Column("env", sa.String(8), nullable=False),
            sa.Column("version", sa.String(64), nullable=False),
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("contract_version", sa.String(64), nullable=False),
            sa.Column("status", sa.String(16), nullable=False, server_default="active"),
            sa.Column("manifest_json", sa.JSON(), nullable=False,
                      server_default=_json_default()),
            sa.Column("lineage", sa.JSON(), nullable=False,
                      server_default=_json_default()),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.Column("updated_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.UniqueConstraint("id", "tenant_id", "env",
                                name="uq_ac_applications_id_scope"),
            sa.UniqueConstraint("application_id", "tenant_id", "env",
                                name="uq_ac_applications_identity_scope"),
            sa.CheckConstraint("length(trim(tenant_id)) > 0",
                               name="ck_ac_applications_tenant_required"),
            sa.CheckConstraint("length(trim(application_id)) > 0",
                               name="ck_ac_applications_id_required"),
            sa.CheckConstraint("length(trim(name)) > 0",
                               name="ck_ac_applications_name_required"),
            sa.CheckConstraint("env IN ('sim','prod')",
                               name="ck_ac_applications_env"),
            sa.CheckConstraint("length(trim(version)) > 0",
                               name="ck_ac_applications_version"),
            sa.CheckConstraint("status IN ('active','inactive','retired')",
                               name="ck_ac_applications_status"),
        )
        _create_indexes("agent_control_applications", (
            ("tenant_id", ["tenant_id"]), ("env", ["env"]),
            ("tenant_env", ["tenant_id", "env"])))

    if not _has("agent_control_capabilities"):
        op.create_table(
            "agent_control_capabilities",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("application_id", sa.String(128), nullable=False),
            sa.Column("tenant_id", sa.String(128), nullable=False),
            sa.Column("env", sa.String(8), nullable=False),
            sa.Column("version", sa.String(64), nullable=False),
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("access", sa.String(8), nullable=False),
            sa.Column("operation_scope", sa.JSON(), nullable=False,
                      server_default=_list_default()),
            sa.Column("risk_level", sa.String(16), nullable=False),
            sa.Column("approval_required", sa.Boolean(), nullable=False,
                      server_default=sa.false()),
            sa.Column("approval_role", sa.String(64), nullable=False,
                      server_default=""),
            sa.Column("idempotency_key", sa.String(255), nullable=False,
                      server_default=""),
            sa.Column("input_schema", sa.JSON(), nullable=False,
                      server_default=_json_default()),
            sa.Column("output_schema", sa.JSON(), nullable=False,
                      server_default=_json_default()),
            sa.Column("timeout_ms", sa.Integer(), nullable=False,
                      server_default="30000"),
            sa.Column("status", sa.String(16), nullable=False,
                      server_default="active"),
            sa.Column("lineage", sa.JSON(), nullable=False,
                      server_default=_json_default()),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.Column("updated_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.ForeignKeyConstraint(
                ["application_id", "tenant_id", "env"],
                ["agent_control_applications.application_id",
                 "agent_control_applications.tenant_id",
                 "agent_control_applications.env"], ondelete="CASCADE"),
            sa.UniqueConstraint("id", "tenant_id", "env",
                                name="uq_ac_capabilities_id_scope"),
            sa.UniqueConstraint("application_id", "name", "version",
                                "tenant_id", "env",
                                name="uq_ac_capabilities_identity_scope"),
            sa.CheckConstraint("length(trim(tenant_id)) > 0",
                               name="ck_ac_capabilities_tenant_required"),
            sa.CheckConstraint("length(trim(application_id)) > 0",
                               name="ck_ac_capabilities_app_required"),
            sa.CheckConstraint("length(trim(name)) > 0",
                               name="ck_ac_capabilities_name_required"),
            sa.CheckConstraint("env IN ('sim','prod')",
                               name="ck_ac_capabilities_env"),
            sa.CheckConstraint("length(trim(version)) > 0",
                               name="ck_ac_capabilities_version"),
            sa.CheckConstraint("access IN ('read','write')",
                               name="ck_ac_capabilities_access"),
            sa.CheckConstraint("risk_level IN ('low','medium','high','critical')",
                               name="ck_ac_capabilities_risk"),
            sa.CheckConstraint("status IN ('active','inactive','retired')",
                               name="ck_ac_capabilities_status"),
            sa.CheckConstraint(
                "access != 'write' OR length(trim(idempotency_key)) > 0",
                name="ck_ac_capabilities_write_idempotency"),
            sa.CheckConstraint(
                "NOT (access = 'write' AND risk_level IN ('high','critical')) "
                "OR approval_required IS TRUE",
                name="ck_ac_capabilities_high_write_approval"),
            sa.CheckConstraint(
                "approval_required IS FALSE OR length(trim(approval_role)) > 0",
                name="ck_ac_capabilities_approval_role"),
        )
        _create_indexes("agent_control_capabilities", (
            ("tenant_id", ["tenant_id"]), ("env", ["env"]),
            ("tenant_env", ["tenant_id", "env"])))

    if not _has("agent_control_connectors"):
        op.create_table(
            "agent_control_connectors",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("connector_id", sa.String(128), nullable=False),
            sa.Column("tenant_id", sa.String(128), nullable=False),
            sa.Column("env", sa.String(8), nullable=False),
            sa.Column("version", sa.String(64), nullable=False),
            sa.Column("protocol", sa.String(16), nullable=False),
            sa.Column("endpoint", sa.String(512), nullable=False),
            sa.Column("secret_ref", sa.String(256), nullable=False,
                      server_default=""),
            sa.Column("config", sa.JSON(), nullable=False,
                      server_default=_json_default()),
            sa.Column("retry_policy", sa.JSON(), nullable=False,
                      server_default=_json_default()),
            sa.Column("status", sa.String(16), nullable=False,
                      server_default="active"),
            sa.Column("lineage", sa.JSON(), nullable=False,
                      server_default=_json_default()),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.Column("updated_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.UniqueConstraint("id", "tenant_id", "env",
                                name="uq_ac_connectors_id_scope"),
            sa.UniqueConstraint("connector_id", "tenant_id", "env",
                                name="uq_ac_connectors_identity_scope"),
            sa.CheckConstraint("length(trim(tenant_id)) > 0",
                               name="ck_ac_connectors_tenant_required"),
            sa.CheckConstraint("length(trim(connector_id)) > 0",
                               name="ck_ac_connectors_id_required"),
            sa.CheckConstraint("length(trim(endpoint)) > 0",
                               name="ck_ac_connectors_endpoint_required"),
            sa.CheckConstraint("env IN ('sim','prod')",
                               name="ck_ac_connectors_env"),
            sa.CheckConstraint("length(trim(version)) > 0",
                               name="ck_ac_connectors_version"),
            sa.CheckConstraint(
                "protocol IN ('http_api','data_api','kafka','s3','mcp')",
                name="ck_ac_connectors_protocol"),
            sa.CheckConstraint("status IN ('active','inactive','retired')",
                               name="ck_ac_connectors_status"),
        )
        _create_indexes("agent_control_connectors", (
            ("tenant_id", ["tenant_id"]), ("env", ["env"]),
            ("tenant_env", ["tenant_id", "env"])))

    if not _has("agent_control_data_sources"):
        op.create_table(
            "agent_control_data_sources",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("source_id", sa.String(128), nullable=False),
            sa.Column("connector_id", sa.String(128), nullable=True),
            sa.Column("tenant_id", sa.String(128), nullable=False),
            sa.Column("env", sa.String(8), nullable=False),
            sa.Column("version", sa.String(64), nullable=False),
            sa.Column("protocol", sa.String(16), nullable=False),
            sa.Column("endpoint", sa.String(512), nullable=False),
            sa.Column("schema_allowlist", sa.JSON(), nullable=False,
                      server_default=_list_default()),
            sa.Column("table_allowlist", sa.JSON(), nullable=False,
                      server_default=_list_default()),
            sa.Column("field_allowlist", sa.JSON(), nullable=False,
                      server_default=_list_default()),
            sa.Column("data_classification", sa.String(16), nullable=False),
            sa.Column("freshness_sla_seconds", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("secret_ref", sa.String(256), nullable=False,
                      server_default=""),
            sa.Column("access_mode", sa.String(16), nullable=False,
                      server_default="read_only"),
            sa.Column("status", sa.String(16), nullable=False,
                      server_default="active"),
            sa.Column("lineage", sa.JSON(), nullable=False,
                      server_default=_json_default()),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.Column("updated_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.ForeignKeyConstraint(
                ["connector_id", "tenant_id", "env"],
                ["agent_control_connectors.connector_id",
                 "agent_control_connectors.tenant_id",
                 "agent_control_connectors.env"], ondelete="RESTRICT"),
            sa.UniqueConstraint("id", "tenant_id", "env",
                                name="uq_ac_sources_id_scope"),
            sa.UniqueConstraint("source_id", "tenant_id", "env",
                                name="uq_ac_sources_identity_scope"),
            sa.CheckConstraint("length(trim(tenant_id)) > 0",
                               name="ck_ac_sources_tenant_required"),
            sa.CheckConstraint("length(trim(source_id)) > 0",
                               name="ck_ac_sources_id_required"),
            sa.CheckConstraint("length(trim(endpoint)) > 0",
                               name="ck_ac_sources_endpoint_required"),
            sa.CheckConstraint("env IN ('sim','prod')",
                               name="ck_ac_sources_env"),
            sa.CheckConstraint("length(trim(version)) > 0",
                               name="ck_ac_sources_version"),
            sa.CheckConstraint(
                "protocol IN ('http_api','data_api','kafka','s3','mcp')",
                name="ck_ac_sources_protocol"),
            sa.CheckConstraint(
                "data_classification IN ('public','internal','confidential','restricted')",
                name="ck_ac_sources_classification"),
            sa.CheckConstraint("access_mode IN ('read_only','read_write')",
                               name="ck_ac_sources_access_mode"),
            sa.CheckConstraint("status IN ('active','inactive','retired')",
                               name="ck_ac_sources_status"),
        )
        _create_indexes("agent_control_data_sources", (
            ("tenant_id", ["tenant_id"]), ("env", ["env"]),
            ("tenant_env", ["tenant_id", "env"])))

    if not _has("agent_control_access_policies"):
        op.create_table(
            "agent_control_access_policies",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("policy_id", sa.String(128), nullable=False),
            sa.Column("application_id", sa.String(128), nullable=False),
            sa.Column("tenant_id", sa.String(128), nullable=False),
            sa.Column("env", sa.String(8), nullable=False),
            sa.Column("version", sa.String(64), nullable=False),
            sa.Column("effect", sa.String(8), nullable=False, server_default="deny"),
            sa.Column("operation_scope", sa.JSON(), nullable=False,
                      server_default=_list_default()),
            sa.Column("resource_scope", sa.JSON(), nullable=False,
                      server_default=_list_default()),
            sa.Column("approval_required", sa.Boolean(), nullable=False,
                      server_default=sa.false()),
            sa.Column("approval_role", sa.String(64), nullable=False,
                      server_default=""),
            sa.Column("policy_json", sa.JSON(), nullable=False,
                      server_default=_json_default()),
            sa.Column("status", sa.String(16), nullable=False,
                      server_default="active"),
            sa.Column("lineage", sa.JSON(), nullable=False,
                      server_default=_json_default()),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.Column("updated_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.ForeignKeyConstraint(
                ["application_id", "tenant_id", "env"],
                ["agent_control_applications.application_id",
                 "agent_control_applications.tenant_id",
                 "agent_control_applications.env"], ondelete="CASCADE"),
            sa.UniqueConstraint("id", "tenant_id", "env",
                                name="uq_ac_policies_id_scope"),
            sa.UniqueConstraint("policy_id", "tenant_id", "env",
                                name="uq_ac_policies_identity_scope"),
            sa.CheckConstraint("length(trim(tenant_id)) > 0",
                               name="ck_ac_policies_tenant_required"),
            sa.CheckConstraint("length(trim(policy_id)) > 0",
                               name="ck_ac_policies_id_required"),
            sa.CheckConstraint("length(trim(application_id)) > 0",
                               name="ck_ac_policies_app_required"),
            sa.CheckConstraint("env IN ('sim','prod')",
                               name="ck_ac_policies_env"),
            sa.CheckConstraint("length(trim(version)) > 0",
                               name="ck_ac_policies_version"),
            sa.CheckConstraint("effect IN ('allow','deny')",
                               name="ck_ac_policies_effect"),
            sa.CheckConstraint("status IN ('active','inactive','retired')",
                               name="ck_ac_policies_status"),
            sa.CheckConstraint(
                "approval_required IS FALSE OR length(trim(approval_role)) > 0",
                name="ck_ac_policies_approval_role"),
        )
        _create_indexes("agent_control_access_policies", (
            ("tenant_id", ["tenant_id"]), ("env", ["env"]),
            ("tenant_env", ["tenant_id", "env"])))

    if not _has("agent_control_bindings"):
        op.create_table(
            "agent_control_bindings",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("binding_id", sa.String(128), nullable=False),
            sa.Column("tenant_id", sa.String(128), nullable=False),
            sa.Column("env", sa.String(8), nullable=False),
            sa.Column("version", sa.String(64), nullable=False),
            sa.Column("application_id", sa.String(128), nullable=False),
            sa.Column("capability_name", sa.String(128), nullable=False),
            sa.Column("capability_version", sa.String(64), nullable=False),
            sa.Column("data_source_id", sa.String(128), nullable=False),
            sa.Column("policy_id", sa.String(128), nullable=True),
            sa.Column("operation_scope", sa.JSON(), nullable=False,
                      server_default=_list_default()),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
            sa.Column("approval_ref", sa.String(256), nullable=False,
                      server_default=""),
            sa.Column("revoked", sa.Boolean(), nullable=False,
                      server_default=sa.false()),
            sa.Column("status", sa.String(16), nullable=False,
                      server_default="active"),
            sa.Column("lineage", sa.JSON(), nullable=False,
                      server_default=_json_default()),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.Column("updated_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.ForeignKeyConstraint(
                ["application_id", "tenant_id", "env"],
                ["agent_control_applications.application_id",
                 "agent_control_applications.tenant_id",
                 "agent_control_applications.env"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(
                ["application_id", "capability_name", "capability_version",
                 "tenant_id", "env"],
                ["agent_control_capabilities.application_id",
                 "agent_control_capabilities.name",
                 "agent_control_capabilities.version",
                 "agent_control_capabilities.tenant_id",
                 "agent_control_capabilities.env"], ondelete="RESTRICT"),
            sa.ForeignKeyConstraint(
                ["data_source_id", "tenant_id", "env"],
                ["agent_control_data_sources.source_id",
                 "agent_control_data_sources.tenant_id",
                 "agent_control_data_sources.env"], ondelete="RESTRICT"),
            sa.ForeignKeyConstraint(
                ["policy_id", "tenant_id", "env"],
                ["agent_control_access_policies.policy_id",
                 "agent_control_access_policies.tenant_id",
                 "agent_control_access_policies.env"], ondelete="RESTRICT"),
            sa.UniqueConstraint("id", "tenant_id", "env",
                                name="uq_ac_bindings_id_scope"),
            sa.UniqueConstraint("binding_id", "tenant_id", "env",
                                name="uq_ac_bindings_identity_scope"),
            sa.CheckConstraint("length(trim(tenant_id)) > 0",
                               name="ck_ac_bindings_tenant_required"),
            sa.CheckConstraint("length(trim(binding_id)) > 0",
                               name="ck_ac_bindings_id_required"),
            sa.CheckConstraint("length(trim(application_id)) > 0",
                               name="ck_ac_bindings_app_required"),
            sa.CheckConstraint("length(trim(capability_name)) > 0",
                               name="ck_ac_bindings_capability_required"),
            sa.CheckConstraint("length(trim(data_source_id)) > 0",
                               name="ck_ac_bindings_source_required"),
            sa.CheckConstraint("env IN ('sim','prod')",
                               name="ck_ac_bindings_env"),
            sa.CheckConstraint("length(trim(version)) > 0",
                               name="ck_ac_bindings_version"),
            sa.CheckConstraint("length(trim(capability_version)) > 0",
                               name="ck_ac_bindings_capability_version"),
            sa.CheckConstraint("status IN ('active','revoked','expired')",
                               name="ck_ac_bindings_status"),
            sa.CheckConstraint("expires_at IS NOT NULL",
                               name="ck_ac_bindings_expiry"),
            sa.CheckConstraint("revoked IS FALSE OR status = 'revoked'",
                               name="ck_ac_bindings_revoked_status"),
        )
        _create_indexes("agent_control_bindings", (
            ("tenant_id", ["tenant_id"]), ("env", ["env"]),
            ("tenant_env_status", ["tenant_id", "env", "status"]),
            ("expiry", ["tenant_id", "env", "expires_at"])))

    # Limit RLS to the six control-plane tables. SQLite simply skips this
    # branch; PostgreSQL shared-fallback deployments cannot affect other
    # platform tables.
    if op.get_bind().dialect.name == "postgresql":
        op.execute(_AGENT_CONTROL_RLS_SQL)


def downgrade() -> None:
    for table in (
        "agent_control_bindings", "agent_control_access_policies",
        "agent_control_data_sources", "agent_control_connectors",
        "agent_control_capabilities", "agent_control_applications",
    ):
        if _has(table):
            op.drop_table(table)
