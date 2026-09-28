"""Immutable thor_0001 DDL, frozen before Commerce authority retirement.

The 108-table schema, PostgreSQL enums, defaults, indexes and RLS match the
original thor_0001 digest. Never regenerate this revision from runtime models.
Nonempty databases still require an explicit legacy adoption procedure.
"""
from __future__ import annotations

import hashlib
import json

import sqlalchemy as sa
from alembic import op
from alembic.migration import MigrationContext
from alembic.operations import Operations


revision = "thor_0001"
down_revision = None
branch_labels = None
depends_on = None

EXPECTED_SCHEMA_DIGEST = '7879dd8eb7fa2fb09c6dadb3f7894f5f1297c0606d1c398b73456a60c8cf3770'
RLS_SQL = "\nDO $$\nDECLARE t RECORD;\nBEGIN\n  FOR t IN\n    -- Apply only to base tables: compatibility views such as agent_memory\n    -- may also expose tenant_id, but ALTER TABLE ... ENABLE ROW LEVEL\n    -- SECURITY on a view raises WrongObjectType and aborts the migration.\n    SELECT c.table_name FROM information_schema.columns c\n    JOIN information_schema.tables tb\n      ON tb.table_schema = c.table_schema AND tb.table_name = c.table_name\n    WHERE c.column_name = 'tenant_id' AND c.table_schema = 'public'\n      AND tb.table_type = 'BASE TABLE'\n  LOOP\n    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t.table_name);\n    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t.table_name);\n    EXECUTE format('DROP POLICY IF EXISTS tenant_isolation ON %I', t.table_name);\n    EXECUTE format(\n      'CREATE POLICY tenant_isolation ON %I USING '\n      '(tenant_id = current_setting(''app.tenant_id'', true) '\n      ' OR current_setting(''app.is_service'', true) = ''true'') '\n      'WITH CHECK (tenant_id = current_setting(''app.tenant_id'', true) '\n      ' OR current_setting(''app.is_service'', true) = ''true'')', t.table_name);\n  END LOOP;\nEND $$;\n"


def _create_schema(ops) -> None:
    ops.create_table('agent_control_applications',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('application_id', sa.String(length=128), nullable=False),
        sa.Column('tenant_id', sa.String(length=128), nullable=False),
        sa.Column('env', sa.String(length=8), nullable=False),
        sa.Column('version', sa.String(length=64), nullable=False),
        sa.Column('name', sa.String(length=128), nullable=False),
        sa.Column('contract_version', sa.String(length=64), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('manifest_json', sa.JSON(), nullable=False),
        sa.Column('lineage', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("env IN ('sim','prod')", name='ck_ac_applications_env'),
        sa.CheckConstraint("status IN ('active','inactive','retired')", name='ck_ac_applications_status'),
        sa.CheckConstraint('length(trim(application_id)) > 0', name='ck_ac_applications_id_required'),
        sa.CheckConstraint('length(trim(name)) > 0', name='ck_ac_applications_name_required'),
        sa.CheckConstraint('length(trim(tenant_id)) > 0', name='ck_ac_applications_tenant_required'),
        sa.CheckConstraint('length(trim(version)) > 0', name='ck_ac_applications_version'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('application_id', 'tenant_id', 'env', name='uq_ac_applications_identity_scope'),
        sa.UniqueConstraint('id', 'tenant_id', 'env', name='uq_ac_applications_id_scope')
    )
    ops.create_index('ix_ac_applications_tenant_env', 'agent_control_applications', ['tenant_id', 'env'], unique=False)
    ops.create_index(ops.f('ix_agent_control_applications_env'), 'agent_control_applications', ['env'], unique=False)
    ops.create_index(ops.f('ix_agent_control_applications_tenant_id'), 'agent_control_applications', ['tenant_id'], unique=False)
    ops.create_table('agent_control_audit_events',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('action', sa.String(length=128), nullable=False),
        sa.Column('entity_type', sa.String(length=64), nullable=False),
        sa.Column('entity_id', sa.String(length=128), nullable=False),
        sa.Column('tenant_id', sa.String(length=128), nullable=False),
        sa.Column('env', sa.String(length=8), nullable=False),
        sa.Column('version', sa.String(length=64), nullable=False),
        sa.Column('actor_id', sa.String(length=128), nullable=False),
        sa.Column('idempotency_key', sa.String(length=255), nullable=False),
        sa.Column('secret_ref_present', sa.Boolean(), nullable=False),
        sa.Column('details', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("env IN ('sim','prod')", name='ck_ac_audit_env'),
        sa.CheckConstraint('length(trim(action)) > 0', name='ck_ac_audit_action_required'),
        sa.CheckConstraint('length(trim(entity_id)) > 0', name='ck_ac_audit_entity_id_required'),
        sa.CheckConstraint('length(trim(entity_type)) > 0', name='ck_ac_audit_entity_type_required'),
        sa.CheckConstraint('length(trim(tenant_id)) > 0', name='ck_ac_audit_tenant_required'),
        sa.CheckConstraint('length(trim(version)) > 0', name='ck_ac_audit_version_required'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('id', 'tenant_id', 'env', name='uq_ac_audit_id_scope')
    )
    ops.create_index('ix_ac_audit_entity_scope', 'agent_control_audit_events', ['tenant_id', 'env', 'entity_type', 'entity_id'], unique=False)
    ops.create_index('ix_ac_audit_tenant_env_created', 'agent_control_audit_events', ['tenant_id', 'env', 'created_at'], unique=False)
    ops.create_index(ops.f('ix_agent_control_audit_events_env'), 'agent_control_audit_events', ['env'], unique=False)
    ops.create_index(ops.f('ix_agent_control_audit_events_tenant_id'), 'agent_control_audit_events', ['tenant_id'], unique=False)
    ops.create_table('agent_control_connectors',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('connector_id', sa.String(length=128), nullable=False),
        sa.Column('tenant_id', sa.String(length=128), nullable=False),
        sa.Column('env', sa.String(length=8), nullable=False),
        sa.Column('version', sa.String(length=64), nullable=False),
        sa.Column('protocol', sa.String(length=16), nullable=False),
        sa.Column('endpoint', sa.String(length=512), nullable=False),
        sa.Column('secret_ref', sa.String(length=256), nullable=False),
        sa.Column('config', sa.JSON(), nullable=False),
        sa.Column('retry_policy', sa.JSON(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('lineage', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("env IN ('sim','prod')", name='ck_ac_connectors_env'),
        sa.CheckConstraint("protocol IN ('http_api','data_api','kafka','s3','mcp')", name='ck_ac_connectors_protocol'),
        sa.CheckConstraint("status IN ('active','inactive','retired')", name='ck_ac_connectors_status'),
        sa.CheckConstraint('length(trim(connector_id)) > 0', name='ck_ac_connectors_id_required'),
        sa.CheckConstraint('length(trim(endpoint)) > 0', name='ck_ac_connectors_endpoint_required'),
        sa.CheckConstraint('length(trim(tenant_id)) > 0', name='ck_ac_connectors_tenant_required'),
        sa.CheckConstraint('length(trim(version)) > 0', name='ck_ac_connectors_version'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('connector_id', 'tenant_id', 'env', name='uq_ac_connectors_identity_scope'),
        sa.UniqueConstraint('id', 'tenant_id', 'env', name='uq_ac_connectors_id_scope')
    )
    ops.create_index('ix_ac_connectors_tenant_env', 'agent_control_connectors', ['tenant_id', 'env'], unique=False)
    ops.create_index(ops.f('ix_agent_control_connectors_env'), 'agent_control_connectors', ['env'], unique=False)
    ops.create_index(ops.f('ix_agent_control_connectors_tenant_id'), 'agent_control_connectors', ['tenant_id'], unique=False)
    ops.create_table('agent_decisions',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('application_id', sa.String(length=128), nullable=False),
        sa.Column('env', sa.String(length=8), nullable=False),
        sa.Column('domain', sa.String(length=32), nullable=False),
        sa.Column('agent_type', sa.String(length=64), nullable=False),
        sa.Column('source', sa.String(length=32), nullable=False),
        sa.Column('playbook_id', sa.String(length=128), nullable=False),
        sa.Column('playbook_version', sa.Integer(), nullable=False),
        sa.Column('run_id', sa.String(length=36), nullable=False),
        sa.Column('entity_type', sa.String(length=32), nullable=False),
        sa.Column('entity_id', sa.String(length=64), nullable=False),
        sa.Column('hypothesis', sa.Text(), nullable=False),
        sa.Column('action', sa.String(length=128), nullable=False),
        sa.Column('params', sa.JSON(), nullable=False),
        sa.Column('expected_signal', sa.String(length=128), nullable=False),
        sa.Column('expected_direction', sa.String(length=8), nullable=False),
        sa.Column('expected_min_delta', sa.Float(), nullable=False),
        sa.Column('confidence', sa.Float(), nullable=False),
        sa.Column('risk_level', sa.String(length=16), nullable=False),
        sa.Column('reversibility', sa.String(length=16), nullable=False),
        sa.Column('cost_estimate_cents', sa.Integer(), nullable=False),
        sa.Column('activation_lag_sec', sa.Integer(), nullable=False),
        sa.Column('observation_window_sec', sa.Integer(), nullable=False),
        sa.Column('attribution_method', sa.String(length=24), nullable=False),
        sa.Column('rollback_plan', sa.JSON(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('rejected_reason', sa.Text(), nullable=False),
        sa.Column('snapshot_json', sa.JSON(), nullable=False),
        sa.Column('decided_by', sa.String(length=36), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('decided_at', sa.DateTime(), nullable=True),
        sa.Column('acted_at', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('id')
    )
    ops.create_index(ops.f('ix_agent_decisions_agent_type'), 'agent_decisions', ['agent_type'], unique=False)
    ops.create_index(ops.f('ix_agent_decisions_application_id'), 'agent_decisions', ['application_id'], unique=False)
    ops.create_index(ops.f('ix_agent_decisions_created_at'), 'agent_decisions', ['created_at'], unique=False)
    ops.create_index(ops.f('ix_agent_decisions_run_id'), 'agent_decisions', ['run_id'], unique=False)
    ops.create_index(ops.f('ix_agent_decisions_status'), 'agent_decisions', ['status'], unique=False)
    ops.create_index('ix_agent_decisions_tenant_env', 'agent_decisions', ['tenant_id', 'env'], unique=False)
    ops.create_index(ops.f('ix_agent_decisions_tenant_id'), 'agent_decisions', ['tenant_id'], unique=False)
    ops.create_index('ix_agent_decisions_tenant_status', 'agent_decisions', ['tenant_id', 'status', 'created_at'], unique=False)
    ops.create_table('agent_defs',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('application_id', sa.String(length=128), nullable=False),
        sa.Column('name', sa.String(length=64), nullable=False),
        sa.Column('description', sa.Text(), nullable=False),
        sa.Column('instructions', sa.Text(), nullable=False),
        sa.Column('model', sa.String(length=64), nullable=False),
        sa.Column('tools', sa.JSON(), nullable=False),
        sa.Column('handoffs', sa.JSON(), nullable=False),
        sa.Column('as_tool', sa.Boolean(), nullable=False),
        sa.Column('is_default', sa.Boolean(), nullable=False),
        sa.Column('enabled', sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('tenant_id', 'application_id', 'name')
    )
    ops.create_index(ops.f('ix_agent_defs_application_id'), 'agent_defs', ['application_id'], unique=False)
    ops.create_index(ops.f('ix_agent_defs_tenant_id'), 'agent_defs', ['tenant_id'], unique=False)
    ops.create_table('agent_service_accounts',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('name', sa.String(length=128), nullable=False),
        sa.Column('token_hash', sa.String(length=64), nullable=False),
        sa.Column('token_masked', sa.String(length=32), nullable=False),
        sa.Column('role', sa.String(length=32), nullable=False),
        sa.Column('scopes', sa.JSON(), nullable=False),
        sa.Column('active', sa.Boolean(), nullable=False),
        sa.Column('last_used_at', sa.DateTime(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('tenant_id', 'name', name='uq_agent_service_accounts_tenant_name')
    )
    ops.create_index(ops.f('ix_agent_service_accounts_created_at'), 'agent_service_accounts', ['created_at'], unique=False)
    ops.create_index(ops.f('ix_agent_service_accounts_tenant_id'), 'agent_service_accounts', ['tenant_id'], unique=False)
    ops.create_table('agent_trajectories',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('application_id', sa.String(length=128), nullable=False),
        sa.Column('env', sa.String(length=8), nullable=False),
        sa.Column('decision_id', sa.String(length=36), nullable=False),
        sa.Column('run_id', sa.String(length=36), nullable=False),
        sa.Column('agent_type', sa.String(length=64), nullable=False),
        sa.Column('model', sa.String(length=64), nullable=False),
        sa.Column('turns', sa.JSON(), nullable=False),
        sa.Column('outcome_verdict', sa.String(length=16), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )
    ops.create_index(ops.f('ix_agent_trajectories_application_id'), 'agent_trajectories', ['application_id'], unique=False)
    ops.create_index(ops.f('ix_agent_trajectories_created_at'), 'agent_trajectories', ['created_at'], unique=False)
    ops.create_index(ops.f('ix_agent_trajectories_decision_id'), 'agent_trajectories', ['decision_id'], unique=False)
    ops.create_index(ops.f('ix_agent_trajectories_run_id'), 'agent_trajectories', ['run_id'], unique=False)
    ops.create_index('ix_agent_trajectories_tenant_env', 'agent_trajectories', ['tenant_id', 'env'], unique=False)
    ops.create_index(ops.f('ix_agent_trajectories_tenant_id'), 'agent_trajectories', ['tenant_id'], unique=False)
    ops.create_table('agent_versions',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('entity_id', sa.String(length=200), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('content_snapshot', sa.JSON(), nullable=False),
        sa.Column('created_by', sa.String(length=36), nullable=False),
        sa.Column('change_reason', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('entity_id', 'version', name='uq_agent_versions_entity_version')
    )
    ops.create_index(ops.f('ix_agent_versions_entity_id'), 'agent_versions', ['entity_id'], unique=False)
    ops.create_index(ops.f('ix_agent_versions_tenant_id'), 'agent_versions', ['tenant_id'], unique=False)
    ops.create_table('api_keys',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('name', sa.String(length=64), nullable=False),
        sa.Column('newapi_token_id', sa.String(length=64), nullable=False),
        sa.Column('key', sa.String(length=128), nullable=False),
        sa.Column('monthly_token_quota', sa.Integer(), nullable=False),
        sa.Column('enabled', sa.Boolean(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )
    ops.create_index(ops.f('ix_api_keys_tenant_id'), 'api_keys', ['tenant_id'], unique=False)
    ops.create_table('approval_requests',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('run_id', sa.String(length=36), nullable=False),
        sa.Column('tool_call_id', sa.String(length=64), nullable=False),
        sa.Column('tool_name', sa.String(length=128), nullable=False),
        sa.Column('tool_args', sa.JSON(), nullable=False),
        sa.Column('status', sa.Enum('pending', 'approved', 'rejected', 'expired', name='approvalstatus'), nullable=False),
        sa.Column('requested_by', sa.String(length=36), nullable=False),
        sa.Column('decided_by', sa.String(length=36), nullable=False),
        sa.Column('reason', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('decided_at', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('id')
    )
    ops.create_index(ops.f('ix_approval_requests_run_id'), 'approval_requests', ['run_id'], unique=False)
    ops.create_index(ops.f('ix_approval_requests_tenant_id'), 'approval_requests', ['tenant_id'], unique=False)
    ops.create_table('artifacts',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('run_id', sa.String(length=36), nullable=False),
        sa.Column('session_id', sa.String(length=36), nullable=False),
        sa.Column('name', sa.String(length=255), nullable=False),
        sa.Column('storage_key', sa.String(length=512), nullable=False),
        sa.Column('mime_type', sa.String(length=128), nullable=False),
        sa.Column('size_bytes', sa.BigInteger(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )
    ops.create_index(ops.f('ix_artifacts_run_id'), 'artifacts', ['run_id'], unique=False)
    ops.create_index(ops.f('ix_artifacts_session_id'), 'artifacts', ['session_id'], unique=False)
    ops.create_index(ops.f('ix_artifacts_tenant_id'), 'artifacts', ['tenant_id'], unique=False)
    ops.create_table('billing_accounts',
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('stripe_customer_id', sa.String(length=64), nullable=False),
        sa.Column('base_subscription_id', sa.String(length=64), nullable=False),
        sa.Column('usage_subscription_id', sa.String(length=64), nullable=False),
        sa.Column('si_tokens', sa.String(length=64), nullable=False),
        sa.Column('si_sandbox', sa.String(length=64), nullable=False),
        sa.Column('si_seats', sa.String(length=64), nullable=False),
        sa.Column('billing_interval', sa.String(length=16), nullable=False),
        sa.Column('seats_purchased', sa.Integer(), nullable=False),
        sa.Column('waffo_order_id', sa.String(length=64), nullable=False),
        sa.Column('waffo_product_id', sa.String(length=64), nullable=False),
        sa.Column('plan', sa.String(length=32), nullable=False),
        sa.Column('status', sa.String(length=32), nullable=False),
        sa.Column('current_period_end', sa.DateTime(), nullable=True),
        sa.Column('newapi_token_id', sa.String(length=64), nullable=False),
        sa.Column('newapi_token_key', sa.String(length=128), nullable=False),
        sa.Column('monthly_token_quota', sa.Integer(), nullable=False),
        sa.Column('tokens_used', sa.Integer(), nullable=False),
        sa.Column('quota_period_end', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('tenant_id')
    )
    ops.create_table('billing_webhook_receipts',
        sa.Column('provider', sa.String(length=32), nullable=False),
        sa.Column('event_id', sa.String(length=128), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('event_type', sa.String(length=64), nullable=False),
        sa.Column('payload_digest', sa.String(length=64), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint('length(payload_digest) = 64', name='ck_billing_webhook_receipts_digest_sha256'),
        sa.CheckConstraint('length(trim(event_id)) > 0', name='ck_billing_webhook_receipts_event_required'),
        sa.CheckConstraint('length(trim(provider)) > 0', name='ck_billing_webhook_receipts_provider_required'),
        sa.CheckConstraint('length(trim(tenant_id)) > 0', name='ck_billing_webhook_receipts_tenant_required'),
        sa.PrimaryKeyConstraint('provider', 'event_id')
    )
    ops.create_index('ix_billing_webhook_receipts_tenant_created', 'billing_webhook_receipts', ['tenant_id', 'created_at'], unique=False)
    ops.create_index(ops.f('ix_billing_webhook_receipts_tenant_id'), 'billing_webhook_receipts', ['tenant_id'], unique=False)
    ops.create_table('data_quality_alerts',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('run_id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('table_name', sa.String(length=128), nullable=False),
        sa.Column('rule_id', sa.String(length=128), nullable=False),
        sa.Column('severity', sa.String(length=16), nullable=False),
        sa.Column('message', sa.Text(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('acknowledged_at', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('run_id', 'rule_id', name='uq_dq_alerts_run_rule')
    )
    ops.create_index(ops.f('ix_data_quality_alerts_created_at'), 'data_quality_alerts', ['created_at'], unique=False)
    ops.create_index(ops.f('ix_data_quality_alerts_run_id'), 'data_quality_alerts', ['run_id'], unique=False)
    ops.create_index(ops.f('ix_data_quality_alerts_status'), 'data_quality_alerts', ['status'], unique=False)
    ops.create_index(ops.f('ix_data_quality_alerts_table_name'), 'data_quality_alerts', ['table_name'], unique=False)
    ops.create_index(ops.f('ix_data_quality_alerts_tenant_id'), 'data_quality_alerts', ['tenant_id'], unique=False)
    ops.create_index('ix_dq_alerts_tenant_created', 'data_quality_alerts', ['tenant_id', 'created_at'], unique=False)
    ops.create_index('ix_dq_alerts_tenant_status', 'data_quality_alerts', ['tenant_id', 'status'], unique=False)
    ops.create_table('data_quality_rules',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('rule_id', sa.String(length=128), nullable=False),
        sa.Column('table_name', sa.String(length=128), nullable=False),
        sa.Column('rule_type', sa.String(length=24), nullable=False),
        sa.Column('threshold', sa.Float(), nullable=False),
        sa.Column('severity', sa.String(length=16), nullable=False),
        sa.Column('description', sa.Text(), nullable=False),
        sa.Column('enabled', sa.Boolean(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('tenant_id', 'rule_id', name='uq_dq_rules_tenant_rule')
    )
    ops.create_index(ops.f('ix_data_quality_rules_enabled'), 'data_quality_rules', ['enabled'], unique=False)
    ops.create_index(ops.f('ix_data_quality_rules_table_name'), 'data_quality_rules', ['table_name'], unique=False)
    ops.create_index(ops.f('ix_data_quality_rules_tenant_id'), 'data_quality_rules', ['tenant_id'], unique=False)
    ops.create_index('ix_dq_rules_table', 'data_quality_rules', ['tenant_id', 'table_name'], unique=False)
    ops.create_table('data_quality_runs',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('table_name', sa.String(length=128), nullable=False),
        sa.Column('score', sa.Float(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('observations', sa.JSON(), nullable=False),
        sa.Column('checks', sa.JSON(), nullable=False),
        sa.Column('checked_at', sa.DateTime(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )
    ops.create_index(ops.f('ix_data_quality_runs_checked_at'), 'data_quality_runs', ['checked_at'], unique=False)
    ops.create_index(ops.f('ix_data_quality_runs_status'), 'data_quality_runs', ['status'], unique=False)
    ops.create_index(ops.f('ix_data_quality_runs_table_name'), 'data_quality_runs', ['table_name'], unique=False)
    ops.create_index(ops.f('ix_data_quality_runs_tenant_id'), 'data_quality_runs', ['tenant_id'], unique=False)
    ops.create_index('ix_dq_runs_tenant_table_checked', 'data_quality_runs', ['tenant_id', 'table_name', 'checked_at'], unique=False)
    ops.create_table('dataset_publication_requests',
        sa.Column('request_id', sa.String(length=128), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('env', sa.String(length=8), nullable=False),
        sa.Column('dataset_id', sa.String(length=36), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('actor_id', sa.String(length=128), nullable=False),
        sa.Column('fingerprint', sa.String(length=64), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('receipt_json', sa.String(length=2048), nullable=True),
        sa.Column('completed_at', sa.DateTime(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("(status = 'partial' AND receipt_json IS NULL AND completed_at IS NULL) OR (status = 'completed' AND receipt_json IS NOT NULL AND completed_at IS NOT NULL)", name='ck_dataset_pub_request_completion_shape'),
        sa.CheckConstraint("env IN ('sim','prod')", name='ck_dataset_pub_request_env'),
        sa.CheckConstraint("status IN ('partial','completed')", name='ck_dataset_pub_request_status'),
        sa.CheckConstraint('length(fingerprint) = 64', name='ck_dataset_pub_request_fingerprint_length'),
        sa.CheckConstraint('version >= 1', name='ck_dataset_pub_request_version_positive'),
        sa.PrimaryKeyConstraint('request_id')
    )
    ops.create_table('dataset_samples',
        sa.Column('sample_id', sa.String(length=128), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('source', sa.String(length=32), nullable=False),
        sa.Column('consent_scope', sa.String(length=24), nullable=False),
        sa.Column('trajectory_id', sa.String(length=128), nullable=False),
        sa.Column('dataset_id', sa.String(length=36), nullable=False),
        sa.Column('dataset_version_id', sa.String(length=36), nullable=False),
        sa.Column('split_id', sa.String(length=36), nullable=False),
        sa.Column('env', sa.String(length=8), nullable=False),
        sa.Column('privacy_class', sa.String(length=32), nullable=False),
        sa.Column('redaction_version', sa.String(length=64), nullable=False),
        sa.Column('label_source', sa.String(length=64), nullable=False),
        sa.Column('quality_score', sa.Float(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('retention', sa.String(length=32), nullable=False),
        sa.Column('content_uri', sa.String(length=512), nullable=False),
        sa.Column('content_hash', sa.String(length=128), nullable=False),
        sa.Column('metadata_json', sa.JSON(), nullable=False),
        sa.Column('generator_model', sa.String(length=128), nullable=True),
        sa.Column('generator_version', sa.String(length=64), nullable=True),
        sa.Column('generation_prompt', sa.Text(), nullable=True),
        sa.Column('generation_time', sa.DateTime(), nullable=True),
        sa.CheckConstraint("consent_scope IN ('none','own_models','shared_models','absent')", name='ck_dataset_samples_consent_scope'),
        sa.CheckConstraint("env IN ('sim','prod')", name='ck_dataset_samples_env'),
        sa.CheckConstraint("source != 'synthetic' OR (length(trim(generator_model)) > 0 AND length(trim(generator_version)) > 0 AND length(trim(generation_prompt)) > 0 AND generation_time IS NOT NULL)", name='ck_dataset_samples_synthetic_markers'),
        sa.CheckConstraint('length(trim(label_source)) > 0', name='ck_dataset_samples_label_source'),
        sa.CheckConstraint('length(trim(privacy_class)) > 0', name='ck_dataset_samples_privacy_class'),
        sa.CheckConstraint('length(trim(redaction_version)) > 0', name='ck_dataset_samples_redaction_version'),
        sa.CheckConstraint('length(trim(retention)) > 0', name='ck_dataset_samples_retention'),
        sa.CheckConstraint('length(trim(source)) > 0', name='ck_dataset_samples_source_required'),
        sa.CheckConstraint('length(trim(tenant_id)) > 0', name='ck_dataset_samples_tenant_required'),
        sa.CheckConstraint('quality_score >= 0 AND quality_score <= 1', name='ck_dataset_samples_quality_score'),
        sa.PrimaryKeyConstraint('sample_id')
    )
    ops.create_index('ix_dataset_samples_consent', 'dataset_samples', ['tenant_id', 'consent_scope'], unique=False)
    ops.create_index('ix_dataset_samples_dataset_version', 'dataset_samples', ['dataset_id', 'dataset_version_id'], unique=False)
    ops.create_index('ix_dataset_samples_tenant_env', 'dataset_samples', ['tenant_id', 'env'], unique=False)
    ops.create_table('datasets',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('name', sa.String(length=128), nullable=False),
        sa.Column('dataset_type', sa.String(length=32), nullable=False),
        sa.Column('description', sa.Text(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('policy', sa.JSON(), nullable=False),
        sa.Column('retention', sa.String(length=32), nullable=False),
        sa.Column('created_by', sa.String(length=36), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("dataset_type IN ('sft','preference','tool_use','planning','agent_trajectory','failure','hard_example','evaluation','regression','reward','rag','synthetic','distillation')", name='ck_datasets_type'),
        sa.CheckConstraint("status IN ('draft','approved','archived')", name='ck_datasets_status'),
        sa.CheckConstraint('length(trim(name)) > 0', name='ck_datasets_name_required'),
        sa.CheckConstraint('length(trim(tenant_id)) > 0', name='ck_datasets_tenant_required'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('tenant_id', 'name', name='uq_datasets_tenant_name')
    )
    ops.create_index(ops.f('ix_datasets_tenant_id'), 'datasets', ['tenant_id'], unique=False)
    ops.create_index('ix_datasets_tenant_status', 'datasets', ['tenant_id', 'status'], unique=False)
    ops.create_table('decision_outcome_event_outbox',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('decision_id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('event_type', sa.String(length=64), nullable=False),
        sa.Column('aggregate_type', sa.String(length=64), nullable=False),
        sa.Column('aggregate_id', sa.String(length=64), nullable=False),
        sa.Column('idempotency_key', sa.String(length=255), nullable=False),
        sa.Column('payload', sa.JSON(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('attempts', sa.Integer(), nullable=False),
        sa.Column('max_attempts', sa.Integer(), nullable=False),
        sa.Column('available_at', sa.DateTime(), nullable=False),
        sa.Column('locked_at', sa.DateTime(), nullable=True),
        sa.Column('sent_at', sa.DateTime(), nullable=True),
        sa.Column('last_error', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('tenant_id', 'idempotency_key', name='uq_decision_outcome_event_outbox_key')
    )
    ops.create_index(ops.f('ix_decision_outcome_event_outbox_decision_id'), 'decision_outcome_event_outbox', ['decision_id'], unique=False)
    ops.create_index('ix_decision_outcome_event_outbox_due', 'decision_outcome_event_outbox', ['status', 'available_at', 'created_at'], unique=False)
    ops.create_index(ops.f('ix_decision_outcome_event_outbox_status'), 'decision_outcome_event_outbox', ['status'], unique=False)
    ops.create_index(ops.f('ix_decision_outcome_event_outbox_tenant_id'), 'decision_outcome_event_outbox', ['tenant_id'], unique=False)
    ops.create_table('decision_outcomes',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('decision_id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('application_id', sa.String(length=128), nullable=False),
        sa.Column('env', sa.String(length=8), nullable=False),
        sa.Column('window', sa.String(length=16), nullable=False),
        sa.Column('settle_at', sa.DateTime(), nullable=False),
        sa.Column('settled_at', sa.DateTime(), nullable=True),
        sa.Column('observed_signal', sa.String(length=128), nullable=False),
        sa.Column('observed_delta', sa.Float(), nullable=True),
        sa.Column('baseline_value', sa.Float(), nullable=True),
        sa.Column('baseline_source', sa.String(length=24), nullable=False),
        sa.Column('verdict', sa.String(length=16), nullable=False),
        sa.Column('confounded_reason', sa.String(length=64), nullable=False),
        sa.Column('feeds_rsi', sa.Boolean(), nullable=False),
        sa.Column('actual_cost_cents', sa.Integer(), nullable=False),
        sa.Column('correlation_version', sa.Integer(), nullable=False),
        sa.Column('metric_name', sa.String(length=64), nullable=False),
        sa.Column('metric_version', sa.Integer(), nullable=False),
        sa.Column('source_signal_id', sa.String(length=36), nullable=False),
        sa.Column('notes', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('decision_id', 'window', name='uq_decision_outcomes_decision_window')
    )
    ops.create_index(ops.f('ix_decision_outcomes_application_id'), 'decision_outcomes', ['application_id'], unique=False)
    ops.create_index(ops.f('ix_decision_outcomes_decision_id'), 'decision_outcomes', ['decision_id'], unique=False)
    ops.create_index(ops.f('ix_decision_outcomes_settle_at'), 'decision_outcomes', ['settle_at'], unique=False)
    ops.create_index(ops.f('ix_decision_outcomes_tenant_id'), 'decision_outcomes', ['tenant_id'], unique=False)
    ops.create_index('ix_decision_outcomes_tenant_settle', 'decision_outcomes', ['tenant_id', 'settle_at'], unique=False)
    ops.create_table('deletion_request_ledger',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('request_id', sa.String(length=128), nullable=False),
        sa.Column('tenant_id', sa.String(length=128), nullable=False),
        sa.Column('env', sa.String(length=8), nullable=False),
        sa.Column('scope', sa.String(length=16), nullable=False),
        sa.Column('approval_ref', sa.String(length=256), nullable=False),
        sa.Column('fingerprint', sa.String(length=64), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("env IN ('sim','prod')", name='ck_deletion_ledger_env'),
        sa.CheckConstraint("scope = 'full'", name='ck_deletion_ledger_scope'),
        sa.CheckConstraint("status IN ('pending','partial','failed','completed')", name='ck_deletion_ledger_status'),
        sa.CheckConstraint('length(fingerprint) = 64', name='ck_deletion_ledger_fingerprint'),
        sa.CheckConstraint('length(trim(request_id)) > 0', name='ck_deletion_ledger_request_required'),
        sa.CheckConstraint('length(trim(tenant_id)) > 0', name='ck_deletion_ledger_tenant_required'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('request_id', name='uq_deletion_request_ledger_request_id')
    )
    ops.create_index('ix_deletion_ledger_tenant_env_status', 'deletion_request_ledger', ['tenant_id', 'env', 'status'], unique=False)
    ops.create_index(ops.f('ix_deletion_request_ledger_env'), 'deletion_request_ledger', ['env'], unique=False)
    ops.create_index(ops.f('ix_deletion_request_ledger_tenant_id'), 'deletion_request_ledger', ['tenant_id'], unique=False)
    ops.create_table('eval_cases',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('env', sa.String(length=8), nullable=False),
        sa.Column('domain', sa.String(length=32), nullable=False),
        sa.Column('tags', sa.JSON(), nullable=False),
        sa.Column('input_snapshot', sa.JSON(), nullable=False),
        sa.Column('decision_id', sa.String(length=36), nullable=False),
        sa.Column('rejected_reason', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )
    ops.create_index(ops.f('ix_eval_cases_created_at'), 'eval_cases', ['created_at'], unique=False)
    ops.create_index(ops.f('ix_eval_cases_decision_id'), 'eval_cases', ['decision_id'], unique=False)
    ops.create_index('ix_eval_cases_tenant_domain', 'eval_cases', ['tenant_id', 'domain'], unique=False)
    ops.create_index(ops.f('ix_eval_cases_tenant_id'), 'eval_cases', ['tenant_id'], unique=False)
    ops.create_table('eval_registry_cases',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('case_key', sa.String(length=128), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('dataset_key', sa.String(length=128), nullable=False),
        sa.Column('source', sa.String(length=16), nullable=False),
        sa.Column('domain', sa.String(length=32), nullable=False),
        sa.Column('tags', sa.JSON(), nullable=False),
        sa.Column('input_snapshot', sa.JSON(), nullable=False),
        sa.Column('assertions', sa.JSON(), nullable=False),
        sa.Column('scoring_fn', sa.String(length=128), nullable=False),
        sa.Column('n_repeats', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('tenant_id', 'case_key', 'version', name='uq_eval_registry_cases_tenant_key_version')
    )
    ops.create_index('ix_eval_registry_cases_tenant_dataset', 'eval_registry_cases', ['tenant_id', 'dataset_key'], unique=False)
    ops.create_index('ix_eval_registry_cases_tenant_domain', 'eval_registry_cases', ['tenant_id', 'domain'], unique=False)
    ops.create_index(ops.f('ix_eval_registry_cases_tenant_id'), 'eval_registry_cases', ['tenant_id'], unique=False)
    ops.create_table('eval_registry_divergence_reports',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('suite_key', sa.String(length=128), nullable=False),
        sa.Column('domain', sa.String(length=32), nullable=False),
        sa.Column('report_key', sa.String(length=160), nullable=False),
        sa.Column('status', sa.String(length=24), nullable=False),
        sa.Column('window_days', sa.Integer(), nullable=False),
        sa.Column('window_start', sa.DateTime(), nullable=False),
        sa.Column('window_end', sa.DateTime(), nullable=False),
        sa.Column('eval_run_count', sa.Integer(), nullable=False),
        sa.Column('eval_pass_rate', sa.Float(), nullable=True),
        sa.Column('prod_settled_count', sa.Integer(), nullable=False),
        sa.Column('prod_hit_count', sa.Integer(), nullable=False),
        sa.Column('prod_miss_count', sa.Integer(), nullable=False),
        sa.Column('prod_hit_rate', sa.Float(), nullable=True),
        sa.Column('gap', sa.Float(), nullable=True),
        sa.Column('divergence_threshold', sa.Float(), nullable=False),
        sa.Column('min_settled_samples', sa.Integer(), nullable=False),
        sa.Column('correlation', sa.Float(), nullable=True),
        sa.Column('correlation_n_buckets', sa.Integer(), nullable=False),
        sa.Column('alerted', sa.Boolean(), nullable=False),
        sa.Column('gate_frozen', sa.Boolean(), nullable=False),
        sa.Column('detail', sa.Text(), nullable=False),
        sa.Column('generated_at', sa.DateTime(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('tenant_id', 'suite_key', 'report_key', name='uq_eval_registry_divergence_tenant_suite_report')
    )
    ops.create_index(ops.f('ix_eval_registry_divergence_reports_tenant_id'), 'eval_registry_divergence_reports', ['tenant_id'], unique=False)
    ops.create_index('ix_eval_registry_divergence_tenant_suite', 'eval_registry_divergence_reports', ['tenant_id', 'suite_key'], unique=False)
    ops.create_table('eval_registry_evaluators',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('evaluator_key', sa.String(length=128), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('kind', sa.String(length=24), nullable=False),
        sa.Column('config', sa.JSON(), nullable=False),
        sa.Column('description', sa.Text(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('tenant_id', 'evaluator_key', 'version', name='uq_eval_registry_evaluators_tenant_key_version')
    )
    ops.create_index(ops.f('ix_eval_registry_evaluators_tenant_id'), 'eval_registry_evaluators', ['tenant_id'], unique=False)
    ops.create_table('eval_registry_suites',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('suite_key', sa.String(length=128), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('domain', sa.String(length=32), nullable=False),
        sa.Column('description', sa.Text(), nullable=False),
        sa.Column('case_refs', sa.JSON(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('created_by', sa.String(length=36), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('tenant_id', 'suite_key', 'version', name='uq_eval_registry_suites_tenant_key_version')
    )
    ops.create_index(ops.f('ix_eval_registry_suites_tenant_id'), 'eval_registry_suites', ['tenant_id'], unique=False)
    ops.create_index('ix_eval_registry_suites_tenant_key', 'eval_registry_suites', ['tenant_id', 'suite_key'], unique=False)
    ops.create_table('eval_registry_thresholds',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('suite_key', sa.String(length=128), nullable=False),
        sa.Column('baseline_score', sa.Float(), nullable=False),
        sa.Column('gate_threshold', sa.Float(), nullable=False),
        sa.Column('variance_ceiling', sa.Float(), nullable=False),
        sa.Column('held_out_ratio', sa.Float(), nullable=False),
        sa.Column('held_out_salt', sa.String(length=64), nullable=False),
        sa.Column('gate_status', sa.String(length=16), nullable=False),
        sa.Column('frozen_reason', sa.Text(), nullable=False),
        sa.Column('frozen_at', sa.DateTime(), nullable=True),
        sa.Column('approved_by', sa.String(length=36), nullable=False),
        sa.Column('approved_at', sa.DateTime(), nullable=True),
        sa.Column('approval_reason', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('tenant_id', 'suite_key', name='uq_eval_registry_thresholds_tenant_suite')
    )
    ops.create_index(ops.f('ix_eval_registry_thresholds_tenant_id'), 'eval_registry_thresholds', ['tenant_id'], unique=False)
    ops.create_table('execution_dispatch_outbox',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('invocation_id', sa.String(length=36), nullable=False),
        sa.Column('execution_kind', sa.String(length=32), nullable=False),
        sa.Column('execution_id', sa.String(length=36), nullable=False),
        sa.Column('dispatch_generation', sa.Integer(), server_default='0', nullable=False),
        sa.Column('application_id', sa.String(length=128), nullable=False),
        sa.Column('resume', sa.Boolean(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('attempts', sa.Integer(), nullable=False),
        sa.Column('available_at', sa.DateTime(), nullable=False),
        sa.Column('locked_at', sa.DateTime(), nullable=True),
        sa.Column('lock_token', sa.String(length=36), nullable=False),
        sa.Column('dispatched_at', sa.DateTime(), nullable=True),
        sa.Column('last_error', sa.String(length=128), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("execution_kind IN ('run', 'workflow_run')", name='ck_execution_dispatch_outbox_kind'),
        sa.CheckConstraint("status IN ('pending', 'dispatching', 'dispatched', 'dead')", name='ck_execution_dispatch_outbox_status'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('tenant_id', 'execution_kind', 'execution_id', 'dispatch_generation', name='uq_execution_dispatch_outbox_generation')
    )
    ops.create_index('ix_execution_dispatch_outbox_due', 'execution_dispatch_outbox', ['status', 'available_at', 'created_at'], unique=False)
    ops.create_index('ix_execution_dispatch_outbox_tenant', 'execution_dispatch_outbox', ['tenant_id', 'created_at'], unique=False)
    ops.create_table('execution_invocations',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('root_invocation_id', sa.String(length=36), nullable=False),
        sa.Column('parent_invocation_id', sa.String(length=36), nullable=True),
        sa.Column('execution_kind', sa.String(length=32), nullable=False),
        sa.Column('execution_id', sa.String(length=36), nullable=False),
        sa.Column('application_id', sa.String(length=128), nullable=False),
        sa.Column('environment', sa.String(length=64), nullable=False),
        sa.Column('task_revision', sa.Integer(), nullable=False),
        sa.Column('target_kind', sa.String(length=32), nullable=False),
        sa.Column('target_id', sa.String(length=128), nullable=False),
        sa.Column('target_version', sa.String(length=128), nullable=False),
        sa.Column('definition_digest', sa.String(length=128), nullable=False),
        sa.Column('callsite_id', sa.String(length=128), nullable=False),
        sa.Column('iteration_path', sa.String(length=512), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("execution_kind IN ('run', 'workflow_run')", name='ck_execution_invocations_execution_kind'),
        sa.CheckConstraint("target_kind IN ('agent', 'workflow')", name='ck_execution_invocations_target_kind'),
        sa.PrimaryKeyConstraint('id')
    )
    ops.create_index('ix_execution_invocations_execution', 'execution_invocations', ['tenant_id', 'execution_kind', 'execution_id'], unique=True)
    ops.create_index('ix_execution_invocations_parent', 'execution_invocations', ['parent_invocation_id'], unique=False)
    ops.create_index('ix_execution_invocations_tenant_root', 'execution_invocations', ['tenant_id', 'root_invocation_id'], unique=False)
    ops.create_table('execution_waits',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('invocation_id', sa.String(length=36), nullable=False),
        sa.Column('parent_execution_kind', sa.String(length=32), nullable=False),
        sa.Column('parent_execution_id', sa.String(length=36), nullable=False),
        sa.Column('parent_node_id', sa.String(length=128), nullable=False),
        sa.Column('child_execution_kind', sa.String(length=32), nullable=False),
        sa.Column('child_execution_id', sa.String(length=36), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('resume_generation', sa.Integer(), nullable=False),
        sa.Column('deadline_at', sa.DateTime(), nullable=True),
        sa.Column('result_status', sa.String(length=32), nullable=False),
        sa.Column('result', sa.JSON(), nullable=False),
        sa.Column('error', sa.Text(), nullable=False),
        sa.Column('settled_at', sa.DateTime(), nullable=True),
        sa.Column('consumed_at', sa.DateTime(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("child_execution_kind IN ('run', 'workflow_run')", name='ck_execution_waits_child_kind'),
        sa.CheckConstraint("parent_execution_kind IN ('run', 'workflow_run')", name='ck_execution_waits_parent_kind'),
        sa.CheckConstraint("status IN ('pending', 'ready', 'consumed', 'cancelled')", name='ck_execution_waits_status'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('invocation_id', name='uq_execution_waits_invocation'),
        sa.UniqueConstraint('tenant_id', 'parent_execution_kind', 'parent_execution_id', 'parent_node_id', name='uq_execution_waits_parent_node')
    )
    ops.create_index('ix_execution_waits_child', 'execution_waits', ['tenant_id', 'child_execution_kind', 'child_execution_id'], unique=False)
    ops.create_index('ix_execution_waits_parent_status', 'execution_waits', ['tenant_id', 'parent_execution_id', 'status'], unique=False)
    ops.create_index('ix_execution_waits_recovery', 'execution_waits', ['status', 'deadline_at', 'created_at'], unique=False)
    ops.create_table('exogenous_shocks',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('env', sa.String(length=16), nullable=False),
        sa.Column('domain', sa.String(length=64), nullable=False),
        sa.Column('reason', sa.String(length=200), nullable=False),
        sa.Column('starts_at', sa.DateTime(), nullable=False),
        sa.Column('ends_at', sa.DateTime(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )
    ops.create_index('ix_exogenous_shocks_env_domain_window', 'exogenous_shocks', ['env', 'domain', 'starts_at', 'ends_at'], unique=False)
    ops.create_table('experiment_assignments',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('experiment_id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('env', sa.String(length=16), nullable=False),
        sa.Column('unit_type', sa.String(length=64), nullable=False),
        sa.Column('unit_key', sa.String(length=255), nullable=False),
        sa.Column('variant_key', sa.String(length=64), nullable=False),
        sa.Column('assignment_hash', sa.String(length=64), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('experiment_id', 'tenant_id', 'unit_type', 'unit_key', name='uq_experiment_assignments_unit')
    )
    ops.create_index(ops.f('ix_experiment_assignments_env'), 'experiment_assignments', ['env'], unique=False)
    ops.create_index(ops.f('ix_experiment_assignments_experiment_id'), 'experiment_assignments', ['experiment_id'], unique=False)
    ops.create_index(ops.f('ix_experiment_assignments_tenant_id'), 'experiment_assignments', ['tenant_id'], unique=False)
    ops.create_index('ix_experiment_assignments_tenant_unit', 'experiment_assignments', ['tenant_id', 'unit_type', 'unit_key'], unique=False)
    ops.create_table('experiment_guardrail_metrics',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('experiment_id', sa.String(length=36), nullable=False),
        sa.Column('metric_name', sa.String(length=128), nullable=False),
        sa.Column('healthy_direction', sa.String(length=8), nullable=False),
        sa.Column('max_degradation', sa.Float(), nullable=False),
        sa.Column('observation_window', sa.String(length=32), nullable=False),
        sa.Column('enabled', sa.Boolean(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('experiment_id', 'metric_name', name='uq_experiment_guardrail_metric')
    )
    ops.create_index(ops.f('ix_experiment_guardrail_metrics_experiment_id'), 'experiment_guardrail_metrics', ['experiment_id'], unique=False)
    ops.create_table('experiment_holdout_members',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('env', sa.String(length=16), nullable=False),
        sa.Column('unit_type', sa.String(length=64), nullable=False),
        sa.Column('unit_key', sa.String(length=255), nullable=False),
        sa.Column('ratio', sa.Float(), nullable=False),
        sa.Column('reason', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('tenant_id', 'env', 'unit_type', 'unit_key', name='uq_experiment_holdout_member')
    )
    ops.create_index(ops.f('ix_experiment_holdout_members_env'), 'experiment_holdout_members', ['env'], unique=False)
    ops.create_index(ops.f('ix_experiment_holdout_members_tenant_id'), 'experiment_holdout_members', ['tenant_id'], unique=False)
    ops.create_index('ix_experiment_holdout_tenant_unit', 'experiment_holdout_members', ['tenant_id', 'unit_type', 'unit_key'], unique=False)
    ops.create_table('experiment_reports',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('experiment_id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('metric_name', sa.String(length=128), nullable=False),
        sa.Column('metric_source', sa.String(length=200), nullable=False),
        sa.Column('metric_version', sa.Integer(), nullable=True),
        sa.Column('env', sa.String(length=16), nullable=False),
        sa.Column('status', sa.String(length=32), nullable=False),
        sa.Column('control_n', sa.Integer(), nullable=False),
        sa.Column('variant_n', sa.Integer(), nullable=False),
        sa.Column('control_mean', sa.Float(), nullable=True),
        sa.Column('variant_mean', sa.Float(), nullable=True),
        sa.Column('uplift', sa.Float(), nullable=True),
        sa.Column('p_value', sa.Float(), nullable=True),
        sa.Column('significant', sa.Boolean(), nullable=False),
        sa.Column('guardrails_passed', sa.Boolean(), nullable=False),
        sa.Column('eligible_for_promotion', sa.Boolean(), nullable=False),
        sa.Column('guardrails', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint('length(trim(env)) > 0', name='ck_experiment_reports_env_required'),
        sa.PrimaryKeyConstraint('id')
    )
    ops.create_index(ops.f('ix_experiment_reports_env'), 'experiment_reports', ['env'], unique=False)
    ops.create_index(ops.f('ix_experiment_reports_experiment_id'), 'experiment_reports', ['experiment_id'], unique=False)
    ops.create_index('ix_experiment_reports_experiment_metric', 'experiment_reports', ['experiment_id', 'metric_name'], unique=False)
    ops.create_index('ix_experiment_reports_tenant_env', 'experiment_reports', ['tenant_id', 'env'], unique=False)
    ops.create_index(ops.f('ix_experiment_reports_tenant_id'), 'experiment_reports', ['tenant_id'], unique=False)
    ops.create_table('experiment_shadow_decisions',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('experiment_id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('env', sa.String(length=16), nullable=False),
        sa.Column('unit_id', sa.String(length=255), nullable=False),
        sa.Column('candidate_id', sa.String(length=36), nullable=False),
        sa.Column('production_variant', sa.String(length=64), nullable=False),
        sa.Column('shadow_variant', sa.String(length=64), nullable=False),
        sa.Column('production_decision', sa.JSON(), nullable=False),
        sa.Column('shadow_decision', sa.JSON(), nullable=False),
        sa.Column('decision_match', sa.Boolean(), nullable=False),
        sa.Column('production_outcome', sa.Float(), nullable=True),
        sa.Column('counterfactual_outcome', sa.Float(), nullable=True),
        sa.Column('observed_at', sa.DateTime(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint('length(trim(env)) > 0', name='ck_shadow_decisions_env_required'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('experiment_id', 'tenant_id', 'unit_id', 'observed_at', name='uq_shadow_decision_unit_window')
    )
    ops.create_index(ops.f('ix_experiment_shadow_decisions_candidate_id'), 'experiment_shadow_decisions', ['candidate_id'], unique=False)
    ops.create_index(ops.f('ix_experiment_shadow_decisions_env'), 'experiment_shadow_decisions', ['env'], unique=False)
    ops.create_index(ops.f('ix_experiment_shadow_decisions_experiment_id'), 'experiment_shadow_decisions', ['experiment_id'], unique=False)
    ops.create_index(ops.f('ix_experiment_shadow_decisions_observed_at'), 'experiment_shadow_decisions', ['observed_at'], unique=False)
    ops.create_index(ops.f('ix_experiment_shadow_decisions_tenant_id'), 'experiment_shadow_decisions', ['tenant_id'], unique=False)
    ops.create_index('ix_shadow_decisions_experiment_window', 'experiment_shadow_decisions', ['experiment_id', 'env', 'observed_at'], unique=False)
    ops.create_index('ix_shadow_decisions_tenant_window', 'experiment_shadow_decisions', ['tenant_id', 'env', 'observed_at'], unique=False)
    ops.create_table('experiment_stop_conditions',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('experiment_id', sa.String(length=36), nullable=False),
        sa.Column('condition_type', sa.String(length=64), nullable=False),
        sa.Column('config', sa.JSON(), nullable=False),
        sa.Column('consecutive_windows', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(length=24), nullable=False),
        sa.Column('triggered_at', sa.DateTime(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )
    ops.create_index('ix_experiment_stop_conditions_experiment', 'experiment_stop_conditions', ['experiment_id'], unique=False)
    ops.create_index(ops.f('ix_experiment_stop_conditions_experiment_id'), 'experiment_stop_conditions', ['experiment_id'], unique=False)
    ops.create_table('experiment_variants',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('experiment_id', sa.String(length=36), nullable=False),
        sa.Column('key', sa.String(length=64), nullable=False),
        sa.Column('candidate_id', sa.String(length=36), nullable=True),
        sa.Column('is_control', sa.Boolean(), nullable=False),
        sa.Column('allocation', sa.Float(), nullable=False),
        sa.Column('payload', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint('allocation > 0 AND allocation <= 1', name='ck_experiment_variants_allocation'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('experiment_id', 'key', name='uq_experiment_variants_experiment_key')
    )
    ops.create_index(ops.f('ix_experiment_variants_candidate_id'), 'experiment_variants', ['candidate_id'], unique=False)
    ops.create_index('ix_experiment_variants_experiment', 'experiment_variants', ['experiment_id'], unique=False)
    ops.create_index(ops.f('ix_experiment_variants_experiment_id'), 'experiment_variants', ['experiment_id'], unique=False)
    ops.create_table('experiments',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('name', sa.String(length=128), nullable=False),
        sa.Column('domain', sa.String(length=64), nullable=False),
        sa.Column('env', sa.String(length=16), nullable=False),
        sa.Column('unit_type', sa.String(length=64), nullable=False),
        sa.Column('playbook_id', sa.String(length=200), nullable=False),
        sa.Column('candidate_id', sa.String(length=36), nullable=True),
        sa.Column('mode', sa.String(length=32), nullable=False),
        sa.Column('status', sa.String(length=24), nullable=False),
        sa.Column('metrics', sa.JSON(), nullable=False),
        sa.Column('traffic_policy', sa.JSON(), nullable=False),
        sa.Column('observation_window', sa.String(length=32), nullable=False),
        sa.Column('result', sa.JSON(), nullable=True),
        sa.Column('created_by', sa.String(length=36), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.Column('started_at', sa.DateTime(), nullable=True),
        sa.Column('stopped_at', sa.DateTime(), nullable=True),
        sa.CheckConstraint('length(trim(env)) > 0', name='ck_experiments_env_required'),
        sa.CheckConstraint('length(trim(unit_type)) > 0', name='ck_experiments_unit_required'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('tenant_id', 'name', 'env', name='uq_experiments_tenant_name_env')
    )
    ops.create_index(ops.f('ix_experiments_candidate_id'), 'experiments', ['candidate_id'], unique=False)
    ops.create_index(ops.f('ix_experiments_env'), 'experiments', ['env'], unique=False)
    ops.create_index(ops.f('ix_experiments_status'), 'experiments', ['status'], unique=False)
    ops.create_index('ix_experiments_tenant_env_status', 'experiments', ['tenant_id', 'env', 'status'], unique=False)
    ops.create_index(ops.f('ix_experiments_tenant_id'), 'experiments', ['tenant_id'], unique=False)
    ops.create_table('guard_targets',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('env', sa.String(length=16), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('target_id', sa.String(length=200), nullable=False),
        sa.Column('level', sa.String(length=8), nullable=False),
        sa.Column('apply_result_json', sa.JSON(), nullable=False),
        sa.Column('metrics_json', sa.JSON(), nullable=True),
        sa.Column('metric_source_kind', sa.String(length=64), nullable=False),
        sa.Column('metric_source_config_json', sa.JSON(), nullable=False),
        sa.Column('baseline_json', sa.JSON(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('registered_at', sa.DateTime(), nullable=False),
        sa.Column('expires_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('env', 'target_id', name='uq_guard_targets_env_target')
    )
    ops.create_index('ix_guard_targets_status_expires', 'guard_targets', ['status', 'expires_at'], unique=False)
    ops.create_table('lineage_edges',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('src_type', sa.String(length=64), nullable=False),
        sa.Column('src_id', sa.String(length=200), nullable=False),
        sa.Column('dst_type', sa.String(length=64), nullable=False),
        sa.Column('dst_id', sa.String(length=200), nullable=False),
        sa.Column('edge_type', sa.String(length=64), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('src_type', 'src_id', 'dst_type', 'dst_id', 'edge_type', name='uq_lineage_edges_dedupe')
    )
    ops.create_index('ix_lineage_edges_tenant_dst', 'lineage_edges', ['tenant_id', 'dst_type', 'dst_id'], unique=False)
    ops.create_index(ops.f('ix_lineage_edges_tenant_id'), 'lineage_edges', ['tenant_id'], unique=False)
    ops.create_index('ix_lineage_edges_tenant_src', 'lineage_edges', ['tenant_id', 'src_type', 'src_id'], unique=False)
    ops.create_table('mcp_server_defs',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('name', sa.String(length=64), nullable=False),
        sa.Column('url', sa.String(length=255), nullable=False),
        sa.Column('headers', sa.JSON(), nullable=False),
        sa.Column('timeout_seconds', sa.Integer(), nullable=False),
        sa.Column('enabled', sa.Boolean(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('tenant_id', 'name')
    )
    ops.create_index(ops.f('ix_mcp_server_defs_tenant_id'), 'mcp_server_defs', ['tenant_id'], unique=False)
    ops.create_table('memory_items',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('application_id', sa.String(length=128), nullable=False),
        sa.Column('workspace_id', sa.String(length=36), nullable=True),
        sa.Column('session_id', sa.String(length=36), nullable=True),
        sa.Column('run_id', sa.String(length=36), nullable=True),
        sa.Column('user_id', sa.String(length=36), nullable=True),
        sa.Column('scope', sa.String(length=16), nullable=False),
        sa.Column('kind', sa.String(length=32), nullable=False),
        sa.Column('title', sa.String(length=255), nullable=False),
        sa.Column('content', sa.Text(), nullable=False),
        sa.Column('source_type', sa.String(length=32), nullable=False),
        sa.Column('source_id', sa.String(length=64), nullable=False),
        sa.Column('confidence', sa.Float(), nullable=False),
        sa.Column('pinned', sa.Boolean(), nullable=False),
        sa.Column('embedding', sa.JSON(), nullable=True),
        sa.Column('expires_at', sa.DateTime(), nullable=True),
        sa.Column('deleted_at', sa.DateTime(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )
    ops.create_index(ops.f('ix_memory_items_application_id'), 'memory_items', ['application_id'], unique=False)
    ops.create_index(ops.f('ix_memory_items_run_id'), 'memory_items', ['run_id'], unique=False)
    ops.create_index(ops.f('ix_memory_items_session_id'), 'memory_items', ['session_id'], unique=False)
    ops.create_index(ops.f('ix_memory_items_tenant_id'), 'memory_items', ['tenant_id'], unique=False)
    ops.create_index(ops.f('ix_memory_items_user_id'), 'memory_items', ['user_id'], unique=False)
    ops.create_index(ops.f('ix_memory_items_workspace_id'), 'memory_items', ['workspace_id'], unique=False)
    ops.create_index('ix_memory_scope', 'memory_items', ['tenant_id', 'scope', 'workspace_id', 'user_id'], unique=False)
    ops.create_table('metric_specs',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('name', sa.String(length=64), nullable=False),
        sa.Column('display_name', sa.String(length=128), nullable=False),
        sa.Column('business_definition', sa.Text(), nullable=False),
        sa.Column('calc_sql', sa.Text(), nullable=False),
        sa.Column('dimensions', sa.JSON(), nullable=False),
        sa.Column('depends_on_tables', sa.JSON(), nullable=False),
        sa.Column('owner', sa.String(length=64), nullable=False),
        sa.Column('current_version', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )
    ops.create_index(ops.f('ix_metric_specs_name'), 'metric_specs', ['name'], unique=True)
    ops.create_index(ops.f('ix_metric_specs_status'), 'metric_specs', ['status'], unique=False)
    ops.create_table('metric_versions',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('spec_id', sa.String(length=36), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('calc_sql', sa.Text(), nullable=False),
        sa.Column('business_definition', sa.Text(), nullable=False),
        sa.Column('dimensions', sa.JSON(), nullable=False),
        sa.Column('depends_on_tables', sa.JSON(), nullable=False),
        sa.Column('change_reason', sa.Text(), nullable=False),
        sa.Column('created_by', sa.String(length=64), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('spec_id', 'version', name='uq_metric_version_spec_ver')
    )
    ops.create_index(ops.f('ix_metric_versions_spec_id'), 'metric_versions', ['spec_id'], unique=False)
    ops.create_table('model_providers',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('env', sa.String(length=16), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(length=128), nullable=False),
        sa.Column('provider_type', sa.String(length=32), nullable=False),
        sa.Column('endpoint_uri', sa.String(length=512), nullable=False),
        sa.Column('config', sa.JSON(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('lineage', sa.JSON(), nullable=False),
        sa.Column('created_by', sa.String(length=36), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("status IN ('active','inactive')", name='ck_model_providers_status'),
        sa.CheckConstraint('length(trim(env)) > 0', name='ck_model_providers_env_required'),
        sa.CheckConstraint('length(trim(name)) > 0', name='ck_model_providers_name_required'),
        sa.CheckConstraint('length(trim(tenant_id)) > 0', name='ck_model_providers_tenant_required'),
        sa.CheckConstraint('version >= 1', name='ck_model_providers_version_positive'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('id', 'tenant_id', 'env', name='uq_model_providers_id_tenant_env'),
        sa.UniqueConstraint('tenant_id', 'env', 'name', name='uq_model_providers_tenant_env_name')
    )
    ops.create_index(ops.f('ix_model_providers_env'), 'model_providers', ['env'], unique=False)
    ops.create_index('ix_model_providers_tenant_env', 'model_providers', ['tenant_id', 'env'], unique=False)
    ops.create_index(ops.f('ix_model_providers_tenant_id'), 'model_providers', ['tenant_id'], unique=False)
    ops.create_table('model_route_policies',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('env', sa.String(length=16), nullable=False),
        sa.Column('target', sa.String(length=200), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('operation', sa.String(length=16), nullable=False),
        sa.Column('weights', sa.JSON(), nullable=False),
        sa.Column('idempotency_key', sa.String(length=64), nullable=False),
        sa.Column('source_job_id', sa.String(length=64), nullable=False),
        sa.Column('source_candidate_key', sa.String(length=200), nullable=False),
        sa.Column('previous_policy_id', sa.String(length=36), nullable=True),
        sa.Column('lineage', sa.JSON(), nullable=False),
        sa.Column('created_by', sa.String(length=200), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("operation IN ('apply','rollback')", name='ck_model_route_policies_operation'),
        sa.CheckConstraint("status IN ('active','superseded')", name='ck_model_route_policies_status'),
        sa.CheckConstraint('length(trim(env)) > 0', name='ck_model_route_policies_env_required'),
        sa.CheckConstraint('length(trim(idempotency_key)) > 0', name='ck_model_route_policies_idempotency_required'),
        sa.CheckConstraint('length(trim(target)) > 0', name='ck_model_route_policies_target_required'),
        sa.CheckConstraint('length(trim(tenant_id)) > 0', name='ck_model_route_policies_tenant_required'),
        sa.CheckConstraint('version >= 1', name='ck_model_route_policies_version_positive'),
        sa.ForeignKeyConstraint(['previous_policy_id', 'tenant_id', 'env'], ['model_route_policies.id', 'model_route_policies.tenant_id', 'model_route_policies.env'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('id', 'tenant_id', 'env', name='uq_model_route_policies_id_tenant_env'),
        sa.UniqueConstraint('tenant_id', 'env', 'idempotency_key', name='uq_model_route_policies_idempotency'),
        sa.UniqueConstraint('tenant_id', 'env', 'target', 'version', name='uq_model_route_policies_scope_version')
    )
    ops.create_index(ops.f('ix_model_route_policies_env'), 'model_route_policies', ['env'], unique=False)
    ops.create_index('ix_model_route_policies_scope', 'model_route_policies', ['tenant_id', 'env', 'target'], unique=False)
    ops.create_index(ops.f('ix_model_route_policies_tenant_id'), 'model_route_policies', ['tenant_id'], unique=False)
    ops.create_index('uq_model_route_policies_active_scope', 'model_route_policies', ['tenant_id', 'env', 'target'], unique=True, postgresql_where=sa.text("status = 'active'"), sqlite_where=sa.text("status = 'active'"))
    ops.create_table('optimization_candidates',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('job_id', sa.String(length=64), nullable=False),
        sa.Column('candidate_key', sa.String(length=200), nullable=False),
        sa.Column('change_type', sa.String(length=16), nullable=False),
        sa.Column('rsi_level', sa.String(length=8), nullable=False),
        sa.Column('target', sa.String(length=200), nullable=False),
        sa.Column('params', sa.JSON(), nullable=False),
        sa.Column('payload', sa.JSON(), nullable=False),
        sa.Column('experiment_id', sa.String(length=36), nullable=True),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('score', sa.Float(), nullable=True),
        sa.Column('reward', sa.Float(), nullable=True),
        sa.Column('rank', sa.Integer(), nullable=True),
        sa.Column('failure_reason', sa.Text(), nullable=False),
        sa.Column('applied', sa.Boolean(), nullable=False),
        sa.Column('human_confirmed_by', sa.String(length=200), nullable=False),
        sa.Column('human_confirmed_at', sa.String(length=64), nullable=False),
        sa.Column('human_confirmed_role', sa.String(length=64), nullable=False),
        sa.Column('apply_audit', sa.JSON(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('job_id', 'candidate_key', name='uq_optimization_candidates_job_key')
    )
    ops.create_index(ops.f('ix_optimization_candidates_experiment_id'), 'optimization_candidates', ['experiment_id'], unique=False)
    ops.create_index(ops.f('ix_optimization_candidates_job_id'), 'optimization_candidates', ['job_id'], unique=False)
    ops.create_index(ops.f('ix_optimization_candidates_tenant_id'), 'optimization_candidates', ['tenant_id'], unique=False)
    ops.create_index('ix_optimization_candidates_tenant_job', 'optimization_candidates', ['tenant_id', 'job_id'], unique=False)
    ops.create_table('optimization_jobs',
        sa.Column('id', sa.String(length=64), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('kind', sa.String(length=64), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('objective_metric', sa.String(length=128), nullable=False),
        sa.Column('objective_direction', sa.String(length=16), nullable=False),
        sa.Column('objective_description', sa.Text(), nullable=False),
        sa.Column('search_space', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )
    ops.create_index(ops.f('ix_optimization_jobs_status'), 'optimization_jobs', ['status'], unique=False)
    ops.create_index(ops.f('ix_optimization_jobs_tenant_id'), 'optimization_jobs', ['tenant_id'], unique=False)
    ops.create_table('playbooks',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('entity_id', sa.String(length=200), nullable=False),
        sa.Column('playbook_id', sa.String(length=200), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('content_snapshot', sa.JSON(), nullable=False),
        sa.Column('created_by', sa.String(length=36), nullable=False),
        sa.Column('change_reason', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('entity_id', 'version', name='uq_playbooks_entity_version')
    )
    ops.create_index(ops.f('ix_playbooks_entity_id'), 'playbooks', ['entity_id'], unique=False)
    ops.create_index(ops.f('ix_playbooks_playbook_id'), 'playbooks', ['playbook_id'], unique=False)
    ops.create_index(ops.f('ix_playbooks_tenant_id'), 'playbooks', ['tenant_id'], unique=False)
    ops.create_table('report_subscriptions',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('user_id', sa.String(length=36), nullable=False),
        sa.Column('report_type', sa.String(length=48), nullable=False),
        sa.Column('channel', sa.String(length=24), nullable=False),
        sa.Column('schedule', sa.String(length=64), nullable=False),
        sa.Column('parameters', sa.JSON(), nullable=False),
        sa.Column('enabled', sa.Boolean(), nullable=False),
        sa.Column('idempotency_key', sa.String(length=128), nullable=False),
        sa.Column('last_sent_at', sa.DateTime(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('tenant_id', 'idempotency_key', name='uq_report_subscriptions_tenant_idem'),
        sa.UniqueConstraint('tenant_id', 'user_id', 'report_type', 'channel', name='uq_report_subscriptions_target')
    )
    ops.create_index(ops.f('ix_report_subscriptions_enabled'), 'report_subscriptions', ['enabled'], unique=False)
    ops.create_index(ops.f('ix_report_subscriptions_report_type'), 'report_subscriptions', ['report_type'], unique=False)
    ops.create_index(ops.f('ix_report_subscriptions_tenant_id'), 'report_subscriptions', ['tenant_id'], unique=False)
    ops.create_index(ops.f('ix_report_subscriptions_user_id'), 'report_subscriptions', ['user_id'], unique=False)
    ops.create_table('reward_records',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('decision_id', sa.String(length=36), nullable=False),
        sa.Column('spec_key', sa.String(length=128), nullable=False),
        sa.Column('reward_version', sa.Integer(), nullable=False),
        sa.Column('eval_run_id', sa.String(length=36), nullable=True),
        sa.Column('scalar_value', sa.Float(), nullable=False),
        sa.Column('components', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('decision_id', 'spec_key', 'reward_version', name='uq_reward_records_decision_spec_version')
    )
    ops.create_index(ops.f('ix_reward_records_decision_id'), 'reward_records', ['decision_id'], unique=False)
    ops.create_index('ix_reward_records_spec_version', 'reward_records', ['spec_key', 'reward_version'], unique=False)
    ops.create_index(ops.f('ix_reward_records_tenant_id'), 'reward_records', ['tenant_id'], unique=False)
    ops.create_table('reward_specs',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('spec_key', sa.String(length=128), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('kind', sa.String(length=24), nullable=False),
        sa.Column('objective_expr', sa.Text(), nullable=False),
        sa.Column('terms', sa.JSON(), nullable=False),
        sa.Column('description', sa.Text(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('created_by', sa.String(length=36), nullable=False),
        sa.Column('approved_by', sa.String(length=36), nullable=False),
        sa.Column('approved_at', sa.DateTime(), nullable=True),
        sa.Column('approval_reason', sa.Text(), nullable=False),
        sa.Column('proposal_ref', sa.String(length=128), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('tenant_id', 'spec_key', 'version', name='uq_reward_specs_tenant_key_version')
    )
    ops.create_index(ops.f('ix_reward_specs_tenant_id'), 'reward_specs', ['tenant_id'], unique=False)
    ops.create_index('ix_reward_specs_tenant_key', 'reward_specs', ['tenant_id', 'spec_key'], unique=False)
    ops.create_table('risk_incidents',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('rule_id', sa.String(length=36), nullable=False),
        sa.Column('rule_name', sa.String(length=64), nullable=False),
        sa.Column('severity', sa.String(length=16), nullable=False),
        sa.Column('action', sa.String(length=32), nullable=False),
        sa.Column('action_executed', sa.Boolean(), nullable=False),
        sa.Column('context', sa.JSON(), nullable=False),
        sa.Column('metrics', sa.JSON(), nullable=False),
        sa.Column('actions_taken', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )
    ops.create_index(ops.f('ix_risk_incidents_tenant_id'), 'risk_incidents', ['tenant_id'], unique=False)
    ops.create_table('risk_rules',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=True),
        sa.Column('name', sa.String(length=64), nullable=False),
        sa.Column('description', sa.Text(), nullable=False),
        sa.Column('enabled', sa.Boolean(), nullable=False),
        sa.Column('priority', sa.Integer(), nullable=False),
        sa.Column('condition', sa.Text(), nullable=False),
        sa.Column('action', sa.String(length=32), nullable=False),
        sa.Column('action_params', sa.JSON(), nullable=False),
        sa.Column('severity', sa.String(length=16), nullable=False),
        sa.Column('cooldown_seconds', sa.Integer(), nullable=False),
        sa.Column('actions', sa.JSON(), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('updated_by', sa.String(length=36), nullable=False),
        sa.Column('created_by', sa.String(length=36), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('tenant_id', 'name')
    )
    ops.create_index(ops.f('ix_risk_rules_tenant_id'), 'risk_rules', ['tenant_id'], unique=False)
    ops.create_table('rsi_deployment_records',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('env', sa.String(length=16), nullable=False),
        sa.Column('resource_key', sa.String(length=200), nullable=False),
        sa.Column('level', sa.String(length=8), nullable=False),
        sa.Column('change_summary', sa.Text(), nullable=False),
        sa.Column('deployed_at', sa.DateTime(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )
    ops.create_index(ops.f('ix_rsi_deployment_records_deployed_at'), 'rsi_deployment_records', ['deployed_at'], unique=False)
    ops.create_index('ix_rsi_deployment_records_env_deployed_at', 'rsi_deployment_records', ['tenant_id', 'env', 'deployed_at'], unique=False)
    ops.create_index('ix_rsi_deployment_records_env_resource', 'rsi_deployment_records', ['tenant_id', 'env', 'resource_key'], unique=False)
    ops.create_index(ops.f('ix_rsi_deployment_records_tenant_id'), 'rsi_deployment_records', ['tenant_id'], unique=False)
    ops.create_table('run_events',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('run_id', sa.String(length=36), nullable=False),
        sa.Column('seq', sa.Integer(), nullable=False),
        sa.Column('type', sa.String(length=64), nullable=False),
        sa.Column('payload', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )
    ops.create_index(ops.f('ix_run_events_run_id'), 'run_events', ['run_id'], unique=False)
    ops.create_index('ix_run_events_run_seq', 'run_events', ['run_id', 'seq'], unique=True)
    ops.create_index(ops.f('ix_run_events_tenant_id'), 'run_events', ['tenant_id'], unique=False)
    ops.create_table('run_states',
        sa.Column('run_id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('current_agent', sa.String(length=64), nullable=False),
        sa.Column('turn', sa.Integer(), nullable=False),
        sa.Column('history', sa.JSON(), nullable=False),
        sa.Column('state', sa.JSON(), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('pending_tool_call', sa.JSON(), nullable=True),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('run_id')
    )
    ops.create_index(ops.f('ix_run_states_tenant_id'), 'run_states', ['tenant_id'], unique=False)
    ops.create_table('sandbox_sessions',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('session_id', sa.String(length=36), nullable=False),
        sa.Column('namespace', sa.String(length=64), nullable=False),
        sa.Column('pod_name', sa.String(length=64), nullable=False),
        sa.Column('status', sa.String(length=32), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('last_used_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('session_id')
    )
    ops.create_index(ops.f('ix_sandbox_sessions_tenant_id'), 'sandbox_sessions', ['tenant_id'], unique=False)
    ops.create_table('seller_shops',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('store_name', sa.String(length=128), nullable=False),
        sa.Column('store_slug', sa.String(length=64), nullable=False),
        sa.Column('store_logo', sa.String(length=512), nullable=False),
        sa.Column('names', sa.JSON(), nullable=False),
        sa.Column('description', sa.Text(), nullable=False),
        sa.Column('status', sa.String(length=24), nullable=False),
        sa.Column('commission_rate_bps', sa.Integer(), nullable=False),
        sa.Column('contact_email', sa.String(length=255), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('store_slug')
    )
    ops.create_index(ops.f('ix_seller_shops_status'), 'seller_shops', ['status'], unique=False)
    ops.create_index(ops.f('ix_seller_shops_tenant_id'), 'seller_shops', ['tenant_id'], unique=True)
    ops.create_table('session_summaries',
        sa.Column('session_id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('workspace_id', sa.String(length=36), nullable=False),
        sa.Column('summary', sa.Text(), nullable=False),
        sa.Column('last_message_id', sa.String(length=36), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('session_id')
    )
    ops.create_index(ops.f('ix_session_summaries_tenant_id'), 'session_summaries', ['tenant_id'], unique=False)
    ops.create_index(ops.f('ix_session_summaries_workspace_id'), 'session_summaries', ['workspace_id'], unique=False)
    ops.create_table('skill_versions',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('entity_id', sa.String(length=200), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('content_snapshot', sa.JSON(), nullable=False),
        sa.Column('created_by', sa.String(length=36), nullable=False),
        sa.Column('change_reason', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('entity_id', 'version', name='uq_skill_versions_entity_version')
    )
    ops.create_index(ops.f('ix_skill_versions_entity_id'), 'skill_versions', ['entity_id'], unique=False)
    ops.create_index(ops.f('ix_skill_versions_tenant_id'), 'skill_versions', ['tenant_id'], unique=False)
    ops.create_table('skills',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('name', sa.String(length=128), nullable=False),
        sa.Column('description', sa.Text(), nullable=False),
        sa.Column('instructions', sa.Text(), nullable=False),
        sa.Column('enabled', sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )
    ops.create_index(ops.f('ix_skills_tenant_id'), 'skills', ['tenant_id'], unique=False)
    ops.create_table('tenant_policies',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('allowed_tools', sa.JSON(), nullable=False),
        sa.Column('approval_required_tools', sa.JSON(), nullable=False),
        sa.Column('blocked_domains', sa.JSON(), nullable=False),
        sa.Column('max_concurrent_runs', sa.Integer(), nullable=False),
        sa.Column('max_tokens_per_day', sa.BigInteger(), nullable=False),
        sa.Column('max_cost_per_day_usd', sa.Float(), nullable=False),
        sa.Column('max_cost_per_run_usd', sa.Float(), nullable=False),
        sa.Column('training_consent', sa.String(length=16), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('tenant_id')
    )
    ops.create_table('tenants',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('name', sa.String(length=128), nullable=False),
        sa.Column('slug', sa.String(length=64), nullable=False),
        sa.Column('commerce_kind', sa.String(length=24), server_default='merchant', nullable=False),
        sa.Column('plan', sa.String(length=32), nullable=False),
        sa.Column('settings', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("commerce_kind IN ('merchant', 'self_operated')", name='ck_tenants_commerce_kind'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('slug')
    )
    ops.create_index('ix_tenants_commerce_kind', 'tenants', ['commerce_kind'], unique=False)
    ops.create_table('training_configs',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('env', sa.String(length=8), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(length=128), nullable=False),
        sa.Column('config', sa.JSON(), nullable=False),
        sa.Column('seed', sa.Integer(), nullable=False),
        sa.Column('code_version', sa.String(length=256), nullable=False),
        sa.Column('secret_ref', sa.String(length=512), nullable=False),
        sa.Column('lineage', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("env IN ('sim','prod')", name='ck_training_configs_env'),
        sa.CheckConstraint('length(trim(tenant_id)) > 0', name='ck_training_configs_tenant_required'),
        sa.CheckConstraint('seed >= 0', name='ck_training_configs_seed'),
        sa.CheckConstraint('version >= 1', name='ck_training_configs_version'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('id', 'tenant_id', 'env', name='uq_training_configs_id_tenant_env'),
        sa.UniqueConstraint('tenant_id', 'env', 'name', 'version', name='uq_training_configs_tenant_env_name_version')
    )
    ops.create_index(ops.f('ix_training_configs_env'), 'training_configs', ['env'], unique=False)
    ops.create_index('ix_training_configs_tenant_env', 'training_configs', ['tenant_id', 'env'], unique=False)
    ops.create_index(ops.f('ix_training_configs_tenant_id'), 'training_configs', ['tenant_id'], unique=False)
    ops.create_table('usage_records',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('workspace_id', sa.String(length=36), nullable=False),
        sa.Column('run_id', sa.String(length=36), nullable=False),
        sa.Column('kind', sa.String(length=32), nullable=False),
        sa.Column('detail', sa.JSON(), nullable=False),
        sa.Column('quantity', sa.BigInteger(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )
    ops.create_index(ops.f('ix_usage_records_run_id'), 'usage_records', ['run_id'], unique=False)
    ops.create_index(ops.f('ix_usage_records_tenant_id'), 'usage_records', ['tenant_id'], unique=False)
    ops.create_index(ops.f('ix_usage_records_workspace_id'), 'usage_records', ['workspace_id'], unique=False)
    ops.create_table('usage_report_cursors',
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('kind', sa.String(length=32), nullable=False),
        sa.Column('last_reported_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('tenant_id', 'kind')
    )
    ops.create_table('users',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('email', sa.String(length=255), nullable=True),
        sa.Column('phone', sa.String(length=32), nullable=True),
        sa.Column('password_hash', sa.String(length=255), nullable=True),
        sa.Column('display_name', sa.String(length=128), nullable=False),
        sa.Column('is_platform_admin', sa.Boolean(), nullable=False),
        sa.Column('disabled_at', sa.DateTime(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('email'),
        sa.UniqueConstraint('phone')
    )
    ops.create_table('version_operation_outbox',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('event_type', sa.String(length=64), nullable=False),
        sa.Column('aggregate_type', sa.String(length=64), nullable=False),
        sa.Column('aggregate_id', sa.String(length=255), nullable=False),
        sa.Column('idempotency_key', sa.String(length=255), nullable=False),
        sa.Column('payload', sa.JSON(), nullable=False),
        sa.Column('trace_id', sa.String(length=64), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('tenant_id', 'idempotency_key', name='uq_version_operation_outbox_key')
    )
    ops.create_index('ix_version_operation_outbox_tenant', 'version_operation_outbox', ['tenant_id', 'created_at'], unique=False)
    ops.create_table('workflow_defs',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('name', sa.String(length=64), nullable=False),
        sa.Column('description', sa.Text(), nullable=False),
        sa.Column('nodes', sa.JSON(), nullable=False),
        sa.Column('edges', sa.JSON(), nullable=False),
        sa.Column('enabled', sa.Boolean(), nullable=False),
        sa.Column('on_complete', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('tenant_id', 'name')
    )
    ops.create_index(ops.f('ix_workflow_defs_tenant_id'), 'workflow_defs', ['tenant_id'], unique=False)
    ops.create_table('workflow_node_runs',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('run_id', sa.String(length=36), nullable=False),
        sa.Column('workflow_id', sa.String(length=36), nullable=False),
        sa.Column('node_id', sa.String(length=64), nullable=False),
        sa.Column('node_name', sa.String(length=128), nullable=False),
        sa.Column('node_type', sa.String(length=16), nullable=False),
        sa.Column('status', sa.String(length=24), nullable=False),
        sa.Column('input', sa.JSON(), nullable=False),
        sa.Column('output', sa.JSON(), nullable=False),
        sa.Column('attempts', sa.Integer(), nullable=False),
        sa.Column('iter', sa.Integer(), nullable=False),
        sa.Column('error', sa.Text(), nullable=False),
        sa.Column('started_at', sa.DateTime(), nullable=True),
        sa.Column('finished_at', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('id')
    )
    ops.create_index('ix_wf_node_runs_run_node', 'workflow_node_runs', ['run_id', 'node_id'], unique=False)
    ops.create_index(ops.f('ix_workflow_node_runs_run_id'), 'workflow_node_runs', ['run_id'], unique=False)
    ops.create_index(ops.f('ix_workflow_node_runs_status'), 'workflow_node_runs', ['status'], unique=False)
    ops.create_index(ops.f('ix_workflow_node_runs_tenant_id'), 'workflow_node_runs', ['tenant_id'], unique=False)
    ops.create_table('workflow_runs',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('workflow_id', sa.String(length=36), nullable=False),
        sa.Column('status', sa.String(length=20), nullable=False),
        sa.Column('dispatch_generation', sa.Integer(), server_default='0', nullable=False),
        sa.Column('trigger', sa.String(length=16), nullable=False),
        sa.Column('trigger_payload', sa.JSON(), nullable=False),
        sa.Column('context', sa.JSON(), nullable=False),
        sa.Column('requested_by', sa.String(length=36), nullable=False),
        sa.Column('invocation_id', sa.String(length=36), nullable=True),
        sa.Column('parent_run_id', sa.String(length=36), nullable=True),
        sa.Column('parent_node_id', sa.String(length=64), nullable=True),
        sa.Column('error', sa.Text(), nullable=False),
        sa.Column('started_at', sa.DateTime(), nullable=True),
        sa.Column('finished_at', sa.DateTime(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )
    ops.create_index(ops.f('ix_workflow_runs_created_at'), 'workflow_runs', ['created_at'], unique=False)
    ops.create_index(ops.f('ix_workflow_runs_parent_run_id'), 'workflow_runs', ['parent_run_id'], unique=False)
    ops.create_index(ops.f('ix_workflow_runs_status'), 'workflow_runs', ['status'], unique=False)
    ops.create_index(ops.f('ix_workflow_runs_tenant_id'), 'workflow_runs', ['tenant_id'], unique=False)
    ops.create_index(ops.f('ix_workflow_runs_workflow_id'), 'workflow_runs', ['workflow_id'], unique=False)
    ops.create_table('workflow_versions',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('entity_id', sa.String(length=200), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('content_snapshot', sa.JSON(), nullable=False),
        sa.Column('created_by', sa.String(length=36), nullable=False),
        sa.Column('change_reason', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('entity_id', 'version', name='uq_workflow_versions_entity_version')
    )
    ops.create_index(ops.f('ix_workflow_versions_entity_id'), 'workflow_versions', ['entity_id'], unique=False)
    ops.create_index(ops.f('ix_workflow_versions_tenant_id'), 'workflow_versions', ['tenant_id'], unique=False)
    ops.create_table('agent_control_access_policies',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('policy_id', sa.String(length=128), nullable=False),
        sa.Column('application_id', sa.String(length=128), nullable=False),
        sa.Column('tenant_id', sa.String(length=128), nullable=False),
        sa.Column('env', sa.String(length=8), nullable=False),
        sa.Column('version', sa.String(length=64), nullable=False),
        sa.Column('effect', sa.String(length=8), nullable=False),
        sa.Column('operation_scope', sa.JSON(), nullable=False),
        sa.Column('resource_scope', sa.JSON(), nullable=False),
        sa.Column('approval_required', sa.Boolean(), nullable=False),
        sa.Column('approval_role', sa.String(length=64), nullable=False),
        sa.Column('policy_json', sa.JSON(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('lineage', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("effect IN ('allow','deny')", name='ck_ac_policies_effect'),
        sa.CheckConstraint("env IN ('sim','prod')", name='ck_ac_policies_env'),
        sa.CheckConstraint("status IN ('active','inactive','retired')", name='ck_ac_policies_status'),
        sa.CheckConstraint('approval_required IS FALSE OR length(trim(approval_role)) > 0', name='ck_ac_policies_approval_role'),
        sa.CheckConstraint('length(trim(application_id)) > 0', name='ck_ac_policies_app_required'),
        sa.CheckConstraint('length(trim(policy_id)) > 0', name='ck_ac_policies_id_required'),
        sa.CheckConstraint('length(trim(tenant_id)) > 0', name='ck_ac_policies_tenant_required'),
        sa.CheckConstraint('length(trim(version)) > 0', name='ck_ac_policies_version'),
        sa.ForeignKeyConstraint(['application_id', 'tenant_id', 'env'], ['agent_control_applications.application_id', 'agent_control_applications.tenant_id', 'agent_control_applications.env'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('id', 'tenant_id', 'env', name='uq_ac_policies_id_scope'),
        sa.UniqueConstraint('policy_id', 'tenant_id', 'env', name='uq_ac_policies_identity_scope')
    )
    ops.create_index('ix_ac_policies_tenant_env', 'agent_control_access_policies', ['tenant_id', 'env'], unique=False)
    ops.create_index(ops.f('ix_agent_control_access_policies_env'), 'agent_control_access_policies', ['env'], unique=False)
    ops.create_index(ops.f('ix_agent_control_access_policies_tenant_id'), 'agent_control_access_policies', ['tenant_id'], unique=False)
    ops.create_table('agent_control_capabilities',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('application_id', sa.String(length=128), nullable=False),
        sa.Column('tenant_id', sa.String(length=128), nullable=False),
        sa.Column('env', sa.String(length=8), nullable=False),
        sa.Column('version', sa.String(length=64), nullable=False),
        sa.Column('name', sa.String(length=128), nullable=False),
        sa.Column('access', sa.String(length=8), nullable=False),
        sa.Column('operation_scope', sa.JSON(), nullable=False),
        sa.Column('risk_level', sa.String(length=16), nullable=False),
        sa.Column('approval_required', sa.Boolean(), nullable=False),
        sa.Column('approval_role', sa.String(length=64), nullable=False),
        sa.Column('idempotency_key', sa.String(length=255), nullable=False),
        sa.Column('input_schema', sa.JSON(), nullable=False),
        sa.Column('output_schema', sa.JSON(), nullable=False),
        sa.Column('timeout_ms', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('lineage', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("NOT (access = 'write' AND risk_level IN ('high','critical')) OR approval_required IS TRUE", name='ck_ac_capabilities_high_write_approval'),
        sa.CheckConstraint("access != 'write' OR length(trim(idempotency_key)) > 0", name='ck_ac_capabilities_write_idempotency'),
        sa.CheckConstraint("access IN ('read','write')", name='ck_ac_capabilities_access'),
        sa.CheckConstraint("env IN ('sim','prod')", name='ck_ac_capabilities_env'),
        sa.CheckConstraint("risk_level IN ('low','medium','high','critical')", name='ck_ac_capabilities_risk'),
        sa.CheckConstraint("status IN ('active','inactive','retired')", name='ck_ac_capabilities_status'),
        sa.CheckConstraint('approval_required IS FALSE OR length(trim(approval_role)) > 0', name='ck_ac_capabilities_approval_role'),
        sa.CheckConstraint('length(trim(application_id)) > 0', name='ck_ac_capabilities_app_required'),
        sa.CheckConstraint('length(trim(name)) > 0', name='ck_ac_capabilities_name_required'),
        sa.CheckConstraint('length(trim(tenant_id)) > 0', name='ck_ac_capabilities_tenant_required'),
        sa.CheckConstraint('length(trim(version)) > 0', name='ck_ac_capabilities_version'),
        sa.ForeignKeyConstraint(['application_id', 'tenant_id', 'env'], ['agent_control_applications.application_id', 'agent_control_applications.tenant_id', 'agent_control_applications.env'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('application_id', 'name', 'version', 'tenant_id', 'env', name='uq_ac_capabilities_identity_scope'),
        sa.UniqueConstraint('id', 'tenant_id', 'env', name='uq_ac_capabilities_id_scope')
    )
    ops.create_index('ix_ac_capabilities_tenant_env', 'agent_control_capabilities', ['tenant_id', 'env'], unique=False)
    ops.create_index(ops.f('ix_agent_control_capabilities_env'), 'agent_control_capabilities', ['env'], unique=False)
    ops.create_index(ops.f('ix_agent_control_capabilities_tenant_id'), 'agent_control_capabilities', ['tenant_id'], unique=False)
    ops.create_table('agent_control_data_sources',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('source_id', sa.String(length=128), nullable=False),
        sa.Column('connector_id', sa.String(length=128), nullable=True),
        sa.Column('tenant_id', sa.String(length=128), nullable=False),
        sa.Column('env', sa.String(length=8), nullable=False),
        sa.Column('version', sa.String(length=64), nullable=False),
        sa.Column('protocol', sa.String(length=16), nullable=False),
        sa.Column('endpoint', sa.String(length=512), nullable=False),
        sa.Column('schema_allowlist', sa.JSON(), nullable=False),
        sa.Column('table_allowlist', sa.JSON(), nullable=False),
        sa.Column('field_allowlist', sa.JSON(), nullable=False),
        sa.Column('data_classification', sa.String(length=16), nullable=False),
        sa.Column('freshness_sla_seconds', sa.Integer(), nullable=False),
        sa.Column('secret_ref', sa.String(length=256), nullable=False),
        sa.Column('access_mode', sa.String(length=16), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('lineage', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("access_mode IN ('read_only','read_write')", name='ck_ac_sources_access_mode'),
        sa.CheckConstraint("data_classification IN ('public','internal','confidential','restricted')", name='ck_ac_sources_classification'),
        sa.CheckConstraint("env IN ('sim','prod')", name='ck_ac_sources_env'),
        sa.CheckConstraint("protocol IN ('http_api','data_api','kafka','s3','mcp')", name='ck_ac_sources_protocol'),
        sa.CheckConstraint("status IN ('active','inactive','retired')", name='ck_ac_sources_status'),
        sa.CheckConstraint('length(trim(endpoint)) > 0', name='ck_ac_sources_endpoint_required'),
        sa.CheckConstraint('length(trim(source_id)) > 0', name='ck_ac_sources_id_required'),
        sa.CheckConstraint('length(trim(tenant_id)) > 0', name='ck_ac_sources_tenant_required'),
        sa.CheckConstraint('length(trim(version)) > 0', name='ck_ac_sources_version'),
        sa.ForeignKeyConstraint(['connector_id', 'tenant_id', 'env'], ['agent_control_connectors.connector_id', 'agent_control_connectors.tenant_id', 'agent_control_connectors.env'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('id', 'tenant_id', 'env', name='uq_ac_sources_id_scope'),
        sa.UniqueConstraint('source_id', 'tenant_id', 'env', name='uq_ac_sources_identity_scope')
    )
    ops.create_index('ix_ac_sources_tenant_env', 'agent_control_data_sources', ['tenant_id', 'env'], unique=False)
    ops.create_index(ops.f('ix_agent_control_data_sources_env'), 'agent_control_data_sources', ['env'], unique=False)
    ops.create_index(ops.f('ix_agent_control_data_sources_tenant_id'), 'agent_control_data_sources', ['tenant_id'], unique=False)
    ops.create_table('dataset_versions',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('dataset_id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('env', sa.String(length=8), nullable=False),
        sa.Column('manifest_uri', sa.String(length=512), nullable=False),
        sa.Column('manifest_hash', sa.String(length=128), nullable=False),
        sa.Column('sample_count', sa.Integer(), nullable=False),
        sa.Column('quality_score', sa.Float(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('is_frozen', sa.Boolean(), nullable=False),
        sa.Column('policy_snapshot', sa.JSON(), nullable=False),
        sa.Column('lineage', sa.JSON(), nullable=False),
        sa.Column('created_by', sa.String(length=36), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('approved_by', sa.String(length=128), nullable=False),
        sa.Column('approved_at', sa.DateTime(), nullable=True),
        sa.Column('approval_reason', sa.Text(), nullable=False),
        sa.Column('proposal_ref', sa.String(length=256), nullable=False),
        sa.Column('frozen_at', sa.DateTime(), nullable=True),
        sa.CheckConstraint("env IN ('sim','prod')", name='ck_dataset_versions_env'),
        sa.CheckConstraint("status IN ('draft','approved','frozen','archived')", name='ck_dataset_versions_status'),
        sa.CheckConstraint('quality_score >= 0 AND quality_score <= 1', name='ck_dataset_versions_quality_score'),
        sa.CheckConstraint('sample_count >= 0', name='ck_dataset_versions_sample_count'),
        sa.CheckConstraint('version >= 1', name='ck_dataset_versions_version_positive'),
        sa.ForeignKeyConstraint(['dataset_id'], ['datasets.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('dataset_id', 'version', name='uq_dataset_versions_dataset_version')
    )
    ops.create_index(ops.f('ix_dataset_versions_dataset_id'), 'dataset_versions', ['dataset_id'], unique=False)
    ops.create_index('ix_dataset_versions_dataset_status', 'dataset_versions', ['dataset_id', 'status'], unique=False)
    ops.create_index(ops.f('ix_dataset_versions_env'), 'dataset_versions', ['env'], unique=False)
    ops.create_index('ix_dataset_versions_tenant_env', 'dataset_versions', ['tenant_id', 'env'], unique=False)
    ops.create_index(ops.f('ix_dataset_versions_tenant_id'), 'dataset_versions', ['tenant_id'], unique=False)
    ops.create_table('deletion_layer_ledger',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('request_record_id', sa.String(length=36), nullable=False),
        sa.Column('layer', sa.String(length=16), nullable=False),
        sa.Column('state', sa.String(length=16), nullable=False),
        sa.Column('receipt_id', sa.String(length=128), nullable=False),
        sa.Column('summary_sha256', sa.String(length=64), nullable=False),
        sa.Column('recorded_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("layer IN ('pg','lake','doris','dataset')", name='ck_deletion_layer_ledger_layer'),
        sa.CheckConstraint("state IN ('pending','completed','failed')", name='ck_deletion_layer_ledger_state'),
        sa.CheckConstraint('length(summary_sha256) = 64', name='ck_deletion_layer_summary_hash'),
        sa.CheckConstraint('length(trim(receipt_id)) > 0', name='ck_deletion_layer_receipt_required'),
        sa.ForeignKeyConstraint(['request_record_id'], ['deletion_request_ledger.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('request_record_id', 'layer', name='uq_deletion_layer_ledger_request_layer')
    )
    ops.create_index('ix_deletion_layer_ledger_request', 'deletion_layer_ledger', ['request_record_id'], unique=False)
    ops.create_table('eval_registry_runs',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('suite_id', sa.String(length=36), nullable=False),
        sa.Column('run_key', sa.String(length=128), nullable=False),
        sa.Column('trigger', sa.String(length=16), nullable=False),
        sa.Column('change_type', sa.String(length=16), nullable=True),
        sa.Column('candidate_id', sa.String(length=36), nullable=True),
        sa.Column('include_held_out', sa.Boolean(), nullable=False),
        sa.Column('gate_passed', sa.Boolean(), nullable=True),
        sa.Column('pass_rate', sa.Float(), nullable=True),
        sa.Column('visible_pass_rate', sa.Float(), nullable=True),
        sa.Column('held_out_pass_rate', sa.Float(), nullable=True),
        sa.Column('started_at', sa.DateTime(), nullable=False),
        sa.Column('completed_at', sa.DateTime(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['suite_id'], ['eval_registry_suites.id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('tenant_id', 'run_key', name='uq_eval_registry_runs_tenant_run_key')
    )
    ops.create_index(ops.f('ix_eval_registry_runs_candidate_id'), 'eval_registry_runs', ['candidate_id'], unique=False)
    ops.create_index(ops.f('ix_eval_registry_runs_suite_id'), 'eval_registry_runs', ['suite_id'], unique=False)
    ops.create_index(ops.f('ix_eval_registry_runs_tenant_id'), 'eval_registry_runs', ['tenant_id'], unique=False)
    ops.create_table('models',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('env', sa.String(length=16), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(length=128), nullable=False),
        sa.Column('model_type', sa.String(length=24), nullable=False),
        sa.Column('provider_id', sa.String(length=36), nullable=True),
        sa.Column('description', sa.Text(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('metadata_json', sa.JSON(), nullable=False),
        sa.Column('lineage', sa.JSON(), nullable=False),
        sa.Column('created_by', sa.String(length=36), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("model_type IN ('external','open_weight','fine_tuned','distilled','reward','embedding','rerank','judge')", name='ck_models_type'),
        sa.CheckConstraint("status IN ('draft','active','retired')", name='ck_models_status'),
        sa.CheckConstraint('length(trim(env)) > 0', name='ck_models_env_required'),
        sa.CheckConstraint('length(trim(name)) > 0', name='ck_models_name_required'),
        sa.CheckConstraint('length(trim(tenant_id)) > 0', name='ck_models_tenant_required'),
        sa.CheckConstraint('version >= 1', name='ck_models_version_positive'),
        sa.ForeignKeyConstraint(['provider_id', 'tenant_id', 'env'], ['model_providers.id', 'model_providers.tenant_id', 'model_providers.env'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('id', 'tenant_id', 'env', name='uq_models_id_tenant_env'),
        sa.UniqueConstraint('tenant_id', 'env', 'name', name='uq_models_tenant_env_name')
    )
    ops.create_index(ops.f('ix_models_env'), 'models', ['env'], unique=False)
    ops.create_index('ix_models_tenant_env_status', 'models', ['tenant_id', 'env', 'status'], unique=False)
    ops.create_index(ops.f('ix_models_tenant_id'), 'models', ['tenant_id'], unique=False)
    ops.create_table('oauth_identities',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('provider', sa.String(length=32), nullable=False),
        sa.Column('provider_user_id', sa.String(length=128), nullable=False),
        sa.Column('user_id', sa.String(length=36), nullable=False),
        sa.Column('email', sa.String(length=255), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('provider', 'provider_user_id'),
        sa.UniqueConstraint('provider', 'user_id')
    )
    ops.create_index(ops.f('ix_oauth_identities_user_id'), 'oauth_identities', ['user_id'], unique=False)
    ops.create_table('tenant_members',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('user_id', sa.String(length=36), nullable=False),
        sa.Column('role', sa.String(length=32), nullable=False),
        sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('tenant_id', 'user_id')
    )
    ops.create_index(ops.f('ix_tenant_members_tenant_id'), 'tenant_members', ['tenant_id'], unique=False)
    ops.create_index(ops.f('ix_tenant_members_user_id'), 'tenant_members', ['user_id'], unique=False)
    ops.create_table('workspaces',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('name', sa.String(length=128), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ),
        sa.PrimaryKeyConstraint('id')
    )
    ops.create_index(ops.f('ix_workspaces_tenant_id'), 'workspaces', ['tenant_id'], unique=False)
    ops.create_table('agent_control_bindings',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('binding_id', sa.String(length=128), nullable=False),
        sa.Column('tenant_id', sa.String(length=128), nullable=False),
        sa.Column('env', sa.String(length=8), nullable=False),
        sa.Column('version', sa.String(length=64), nullable=False),
        sa.Column('application_id', sa.String(length=128), nullable=False),
        sa.Column('capability_name', sa.String(length=128), nullable=False),
        sa.Column('capability_version', sa.String(length=64), nullable=False),
        sa.Column('data_source_id', sa.String(length=128), nullable=False),
        sa.Column('policy_id', sa.String(length=128), nullable=True),
        sa.Column('operation_scope', sa.JSON(), nullable=False),
        sa.Column('expires_at', sa.DateTime(), nullable=False),
        sa.Column('approval_ref', sa.String(length=256), nullable=False),
        sa.Column('revoked', sa.Boolean(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('lineage', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("env IN ('sim','prod')", name='ck_ac_bindings_env'),
        sa.CheckConstraint("revoked IS FALSE OR status = 'revoked'", name='ck_ac_bindings_revoked_status'),
        sa.CheckConstraint("status IN ('active','revoked','expired')", name='ck_ac_bindings_status'),
        sa.CheckConstraint('expires_at IS NOT NULL', name='ck_ac_bindings_expiry'),
        sa.CheckConstraint('length(trim(application_id)) > 0', name='ck_ac_bindings_app_required'),
        sa.CheckConstraint('length(trim(binding_id)) > 0', name='ck_ac_bindings_id_required'),
        sa.CheckConstraint('length(trim(capability_name)) > 0', name='ck_ac_bindings_capability_required'),
        sa.CheckConstraint('length(trim(capability_version)) > 0', name='ck_ac_bindings_capability_version'),
        sa.CheckConstraint('length(trim(data_source_id)) > 0', name='ck_ac_bindings_source_required'),
        sa.CheckConstraint('length(trim(tenant_id)) > 0', name='ck_ac_bindings_tenant_required'),
        sa.CheckConstraint('length(trim(version)) > 0', name='ck_ac_bindings_version'),
        sa.ForeignKeyConstraint(['application_id', 'capability_name', 'capability_version', 'tenant_id', 'env'], ['agent_control_capabilities.application_id', 'agent_control_capabilities.name', 'agent_control_capabilities.version', 'agent_control_capabilities.tenant_id', 'agent_control_capabilities.env'], ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['application_id', 'tenant_id', 'env'], ['agent_control_applications.application_id', 'agent_control_applications.tenant_id', 'agent_control_applications.env'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['data_source_id', 'tenant_id', 'env'], ['agent_control_data_sources.source_id', 'agent_control_data_sources.tenant_id', 'agent_control_data_sources.env'], ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['policy_id', 'tenant_id', 'env'], ['agent_control_access_policies.policy_id', 'agent_control_access_policies.tenant_id', 'agent_control_access_policies.env'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('binding_id', 'tenant_id', 'env', name='uq_ac_bindings_identity_scope'),
        sa.UniqueConstraint('id', 'tenant_id', 'env', name='uq_ac_bindings_id_scope')
    )
    ops.create_index('ix_ac_bindings_expiry', 'agent_control_bindings', ['tenant_id', 'env', 'expires_at'], unique=False)
    ops.create_index('ix_ac_bindings_tenant_env_status', 'agent_control_bindings', ['tenant_id', 'env', 'status'], unique=False)
    ops.create_index(ops.f('ix_agent_control_bindings_env'), 'agent_control_bindings', ['env'], unique=False)
    ops.create_index(ops.f('ix_agent_control_bindings_tenant_id'), 'agent_control_bindings', ['tenant_id'], unique=False)
    ops.create_table('dataset_published_object_inventory',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('dataset_version_id', sa.String(length=36), nullable=False),
        sa.Column('dataset_id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('env', sa.String(length=8), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('bucket', sa.String(length=128), nullable=False),
        sa.Column('object_key', sa.String(length=512), nullable=False),
        sa.Column('content_sha256', sa.String(length=64), nullable=False),
        sa.Column('published_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("length(trim(bucket)) > 0 AND instr(bucket, '://') = 0 AND instr(bucket, '@') = 0 AND instr(bucket, '/') = 0", name='ck_dataset_published_object_inventory_bucket').ddl_if(dialect='sqlite'),
        sa.CheckConstraint("length(trim(bucket)) > 0 AND strpos(bucket, '://') = 0 AND strpos(bucket, '@') = 0 AND strpos(bucket, '/') = 0", name='ck_dataset_published_object_inventory_bucket').ddl_if(dialect='postgresql'),
        sa.CheckConstraint("length(trim(object_key)) > 0 AND substr(object_key, 1, 1) != '/' AND substr(object_key, -1, 1) != '/' AND instr(object_key, '://') = 0 AND instr(object_key, '@') = 0 AND instr(object_key, '\\') = 0 AND instr(object_key, '..') = 0", name='ck_dataset_published_object_inventory_key').ddl_if(dialect='sqlite'),
        sa.CheckConstraint("length(trim(object_key)) > 0 AND substr(object_key, 1, 1) != '/' AND substr(object_key, -1, 1) != '/' AND strpos(object_key, '://') = 0 AND strpos(object_key, '@') = 0 AND strpos(object_key, '\\') = 0 AND strpos(object_key, '..') = 0", name='ck_dataset_published_object_inventory_key').ddl_if(dialect='postgresql'),
        sa.CheckConstraint('length(content_sha256) = 64', name='ck_dataset_published_object_inventory_sha256'),
        sa.CheckConstraint('version >= 1', name='ck_dataset_published_object_inventory_version'),
        sa.ForeignKeyConstraint(['dataset_id'], ['datasets.id'], ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['dataset_version_id'], ['dataset_versions.id'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('dataset_version_id', name='uq_dataset_published_object_inventory_version')
    )
    ops.create_index(ops.f('ix_dataset_published_object_inventory_env'), 'dataset_published_object_inventory', ['env'], unique=False)
    ops.create_index('ix_dataset_published_object_inventory_scope', 'dataset_published_object_inventory', ['tenant_id', 'env', 'dataset_id'], unique=False)
    ops.create_index(ops.f('ix_dataset_published_object_inventory_tenant_id'), 'dataset_published_object_inventory', ['tenant_id'], unique=False)
    ops.create_table('dataset_splits',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('dataset_version_id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('env', sa.String(length=8), nullable=False),
        sa.Column('name', sa.String(length=16), nullable=False),
        sa.Column('sample_count', sa.Integer(), nullable=False),
        sa.Column('manifest_uri', sa.String(length=512), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("env IN ('sim','prod')", name='ck_dataset_splits_env'),
        sa.CheckConstraint("name IN ('train','eval','test','validation','held_out')", name='ck_dataset_splits_name'),
        sa.CheckConstraint('sample_count >= 0', name='ck_dataset_splits_sample_count'),
        sa.ForeignKeyConstraint(['dataset_version_id'], ['dataset_versions.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('dataset_version_id', 'name', name='uq_dataset_splits_version_name')
    )
    ops.create_index(ops.f('ix_dataset_splits_dataset_version_id'), 'dataset_splits', ['dataset_version_id'], unique=False)
    ops.create_index('ix_dataset_splits_tenant_env', 'dataset_splits', ['tenant_id', 'env'], unique=False)
    ops.create_index(ops.f('ix_dataset_splits_tenant_id'), 'dataset_splits', ['tenant_id'], unique=False)
    ops.create_table('dataset_version_deletion_governance',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('dataset_version_id', sa.String(length=36), nullable=False),
        sa.Column('dataset_id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('env', sa.String(length=8), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('legal_hold', sa.Boolean(), nullable=False),
        sa.Column('retention_until', sa.DateTime(), nullable=False),
        sa.Column('references_clear', sa.Boolean(), nullable=False),
        sa.Column('authority', sa.String(length=128), nullable=False),
        sa.Column('authority_version', sa.String(length=64), nullable=False),
        sa.Column('assessed_at', sa.DateTime(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("env IN ('sim','prod')", name='ck_dataset_deletion_governance_env'),
        sa.CheckConstraint('length(trim(authority)) > 0', name='ck_dataset_deletion_governance_authority'),
        sa.CheckConstraint('length(trim(authority_version)) > 0', name='ck_dataset_deletion_governance_authority_version'),
        sa.CheckConstraint('version >= 1', name='ck_dataset_deletion_governance_version_positive'),
        sa.ForeignKeyConstraint(['dataset_id'], ['datasets.id'], ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['dataset_version_id'], ['dataset_versions.id'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('dataset_version_id', name='uq_dataset_deletion_governance_version'),
        sa.UniqueConstraint('tenant_id', 'env', 'dataset_id', 'version', name='uq_dataset_deletion_governance_scope')
    )
    ops.create_index('ix_dataset_deletion_governance_tenant_env', 'dataset_version_deletion_governance', ['tenant_id', 'env'], unique=False)
    ops.create_index(ops.f('ix_dataset_version_deletion_governance_env'), 'dataset_version_deletion_governance', ['env'], unique=False)
    ops.create_index(ops.f('ix_dataset_version_deletion_governance_tenant_id'), 'dataset_version_deletion_governance', ['tenant_id'], unique=False)
    ops.create_table('eval_registry_results',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('run_id', sa.String(length=36), nullable=False),
        sa.Column('case_id', sa.String(length=36), nullable=False),
        sa.Column('evaluator_id', sa.String(length=36), nullable=True),
        sa.Column('held_out', sa.Boolean(), nullable=False),
        sa.Column('passed', sa.Boolean(), nullable=False),
        sa.Column('soft_score', sa.Float(), nullable=False),
        sa.Column('compliance', sa.Boolean(), nullable=False),
        sa.Column('approval_correct', sa.Boolean(), nullable=False),
        sa.Column('attribution_valid', sa.Boolean(), nullable=False),
        sa.Column('self_consistency', sa.Float(), nullable=False),
        sa.Column('action_efficiency', sa.Float(), nullable=False),
        sa.Column('cost_tokens', sa.Integer(), nullable=False),
        sa.Column('variance', sa.Float(), nullable=False),
        sa.Column('historical_agreement', sa.Float(), nullable=False),
        sa.Column('violated_assertions', sa.JSON(), nullable=False),
        sa.Column('evidence', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['case_id'], ['eval_registry_cases.id'], ),
        sa.ForeignKeyConstraint(['evaluator_id'], ['eval_registry_evaluators.id'], ),
        sa.ForeignKeyConstraint(['run_id'], ['eval_registry_runs.id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('run_id', 'case_id', name='uq_eval_registry_results_run_case')
    )
    ops.create_index(ops.f('ix_eval_registry_results_case_id'), 'eval_registry_results', ['case_id'], unique=False)
    ops.create_index(ops.f('ix_eval_registry_results_run_id'), 'eval_registry_results', ['run_id'], unique=False)
    ops.create_index(ops.f('ix_eval_registry_results_tenant_id'), 'eval_registry_results', ['tenant_id'], unique=False)
    ops.create_table('model_versions',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('model_id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('env', sa.String(length=16), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('model_ref', sa.String(length=256), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('is_routable', sa.Boolean(), nullable=False),
        sa.Column('metadata_json', sa.JSON(), nullable=False),
        sa.Column('lineage', sa.JSON(), nullable=False),
        sa.Column('created_by', sa.String(length=36), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('evaluated_at', sa.DateTime(), nullable=True),
        sa.Column('approved_by', sa.String(length=36), nullable=False),
        sa.Column('approved_at', sa.DateTime(), nullable=True),
        sa.CheckConstraint("status IN ('draft','evaluated','approved','retired')", name='ck_model_versions_status'),
        sa.CheckConstraint('length(trim(env)) > 0', name='ck_model_versions_env_required'),
        sa.CheckConstraint('length(trim(model_ref)) > 0', name='ck_model_versions_ref_required'),
        sa.CheckConstraint('length(trim(tenant_id)) > 0', name='ck_model_versions_tenant_required'),
        sa.CheckConstraint('version >= 1', name='ck_model_versions_version_positive'),
        sa.ForeignKeyConstraint(['model_id', 'tenant_id', 'env'], ['models.id', 'models.tenant_id', 'models.env'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('id', 'tenant_id', 'env', name='uq_model_versions_id_tenant_env'),
        sa.UniqueConstraint('model_id', 'version', name='uq_model_versions_model_version')
    )
    ops.create_index(ops.f('ix_model_versions_env'), 'model_versions', ['env'], unique=False)
    ops.create_index(ops.f('ix_model_versions_model_id'), 'model_versions', ['model_id'], unique=False)
    ops.create_index('ix_model_versions_routing', 'model_versions', ['tenant_id', 'env', 'is_routable'], unique=False)
    ops.create_index('ix_model_versions_tenant_env', 'model_versions', ['tenant_id', 'env'], unique=False)
    ops.create_index(ops.f('ix_model_versions_tenant_id'), 'model_versions', ['tenant_id'], unique=False)
    ops.create_table('sessions',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('workspace_id', sa.String(length=36), nullable=False),
        sa.Column('user_id', sa.String(length=36), nullable=False),
        sa.Column('application_id', sa.String(length=128), nullable=False),
        sa.Column('title', sa.String(length=255), nullable=False),
        sa.Column('status', sa.String(length=32), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], ),
        sa.PrimaryKeyConstraint('id')
    )
    ops.create_index(ops.f('ix_sessions_application_id'), 'sessions', ['application_id'], unique=False)
    ops.create_index(ops.f('ix_sessions_tenant_id'), 'sessions', ['tenant_id'], unique=False)
    ops.create_index(ops.f('ix_sessions_workspace_id'), 'sessions', ['workspace_id'], unique=False)
    ops.create_table('training_datasets',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('env', sa.String(length=8), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('dataset_version_id', sa.String(length=36), nullable=False),
        sa.Column('split', sa.String(length=16), nullable=False),
        sa.Column('sample_count', sa.Integer(), nullable=False),
        sa.Column('content_hash', sa.String(length=128), nullable=False),
        sa.Column('manifest_uri', sa.String(length=512), nullable=False),
        sa.Column('lineage', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("env IN ('sim','prod')", name='ck_training_datasets_env'),
        sa.CheckConstraint("split IN ('train','eval','test','validation','held_out')", name='ck_training_datasets_split'),
        sa.CheckConstraint('length(trim(tenant_id)) > 0', name='ck_training_datasets_tenant_required'),
        sa.CheckConstraint('sample_count >= 0', name='ck_training_datasets_count'),
        sa.CheckConstraint('version >= 1', name='ck_training_datasets_version'),
        sa.ForeignKeyConstraint(['dataset_version_id'], ['dataset_versions.id'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('tenant_id', 'env', 'dataset_version_id', 'split', 'version', name='uq_training_datasets_scope_dataset_split_version')
    )
    ops.create_index(ops.f('ix_training_datasets_env'), 'training_datasets', ['env'], unique=False)
    ops.create_index('ix_training_datasets_tenant_env', 'training_datasets', ['tenant_id', 'env'], unique=False)
    ops.create_index(ops.f('ix_training_datasets_tenant_id'), 'training_datasets', ['tenant_id'], unique=False)
    ops.create_table('training_jobs',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('env', sa.String(length=8), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(length=128), nullable=False),
        sa.Column('trigger', sa.String(length=24), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('base_model', sa.String(length=256), nullable=False),
        sa.Column('dataset_version_id', sa.String(length=36), nullable=False),
        sa.Column('config_id', sa.String(length=36), nullable=False),
        sa.Column('seed', sa.Integer(), nullable=False),
        sa.Column('checkpoint_id', sa.String(length=36), nullable=False),
        sa.Column('code_version', sa.String(length=256), nullable=False),
        sa.Column('secret_ref', sa.String(length=512), nullable=False),
        sa.Column('lineage', sa.JSON(), nullable=False),
        sa.Column('metadata_json', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("env IN ('sim','prod')", name='ck_training_jobs_env'),
        sa.CheckConstraint("status IN ('queued','running','succeeded','failed','cancelled')", name='ck_training_jobs_status'),
        sa.CheckConstraint("trigger IN ('manual','scheduled','threshold','drift','performance','evaluation','experiment')", name='ck_training_jobs_trigger'),
        sa.CheckConstraint('length(trim(tenant_id)) > 0', name='ck_training_jobs_tenant_required'),
        sa.CheckConstraint('seed >= 0', name='ck_training_jobs_seed'),
        sa.CheckConstraint('version >= 1', name='ck_training_jobs_version'),
        sa.ForeignKeyConstraint(['config_id', 'tenant_id', 'env'], ['training_configs.id', 'training_configs.tenant_id', 'training_configs.env'], ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['dataset_version_id'], ['dataset_versions.id'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('id', 'tenant_id', 'env', name='uq_training_jobs_id_tenant_env'),
        sa.UniqueConstraint('tenant_id', 'env', 'name', 'version', name='uq_training_jobs_tenant_env_name_version')
    )
    ops.create_index(ops.f('ix_training_jobs_config_id'), 'training_jobs', ['config_id'], unique=False)
    ops.create_index(ops.f('ix_training_jobs_dataset_version_id'), 'training_jobs', ['dataset_version_id'], unique=False)
    ops.create_index(ops.f('ix_training_jobs_env'), 'training_jobs', ['env'], unique=False)
    ops.create_index('ix_training_jobs_tenant_env_status', 'training_jobs', ['tenant_id', 'env', 'status'], unique=False)
    ops.create_index(ops.f('ix_training_jobs_tenant_id'), 'training_jobs', ['tenant_id'], unique=False)
    ops.create_table('workspace_members',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('workspace_id', sa.String(length=36), nullable=False),
        sa.Column('user_id', sa.String(length=36), nullable=False),
        sa.Column('role', sa.String(length=32), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ),
        sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('workspace_id', 'user_id')
    )
    ops.create_index(ops.f('ix_workspace_members_tenant_id'), 'workspace_members', ['tenant_id'], unique=False)
    ops.create_index(ops.f('ix_workspace_members_user_id'), 'workspace_members', ['user_id'], unique=False)
    ops.create_index(ops.f('ix_workspace_members_workspace_id'), 'workspace_members', ['workspace_id'], unique=False)
    ops.create_table('annotation_tasks',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('task_type', sa.String(length=24), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('target_run_id', sa.String(length=36), nullable=True),
        sa.Column('target_case_id', sa.String(length=36), nullable=True),
        sa.Column('target_decision_id', sa.String(length=36), nullable=True),
        sa.Column('instructions', sa.Text(), nullable=False),
        sa.Column('claimed_by', sa.String(length=36), nullable=False),
        sa.Column('claimed_at', sa.DateTime(), nullable=True),
        sa.Column('claim_ttl_seconds', sa.Integer(), nullable=False),
        sa.Column('submitted_by', sa.String(length=36), nullable=False),
        sa.Column('submitted_at', sa.DateTime(), nullable=True),
        sa.Column('submission_payload', sa.JSON(), nullable=False),
        sa.Column('expired_at', sa.DateTime(), nullable=True),
        sa.Column('eval_result_id', sa.String(length=36), nullable=True),
        sa.Column('consent_scope', sa.String(length=24), nullable=False),
        sa.Column('source', sa.String(length=32), nullable=False),
        sa.Column('created_by', sa.String(length=36), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['eval_result_id'], ['eval_registry_results.id'], ),
        sa.ForeignKeyConstraint(['target_case_id'], ['eval_registry_cases.id'], ),
        sa.ForeignKeyConstraint(['target_run_id'], ['eval_registry_runs.id'], ),
        sa.PrimaryKeyConstraint('id')
    )
    ops.create_index(ops.f('ix_annotation_tasks_status'), 'annotation_tasks', ['status'], unique=False)
    ops.create_index(ops.f('ix_annotation_tasks_target_case_id'), 'annotation_tasks', ['target_case_id'], unique=False)
    ops.create_index(ops.f('ix_annotation_tasks_target_decision_id'), 'annotation_tasks', ['target_decision_id'], unique=False)
    ops.create_index(ops.f('ix_annotation_tasks_target_run_id'), 'annotation_tasks', ['target_run_id'], unique=False)
    ops.create_index(ops.f('ix_annotation_tasks_tenant_id'), 'annotation_tasks', ['tenant_id'], unique=False)
    ops.create_index('ix_annotation_tasks_tenant_status', 'annotation_tasks', ['tenant_id', 'status'], unique=False)
    ops.create_index('ix_annotation_tasks_tenant_type', 'annotation_tasks', ['tenant_id', 'task_type'], unique=False)
    ops.create_table('messages',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('session_id', sa.String(length=36), nullable=False),
        sa.Column('run_id', sa.String(length=36), nullable=True),
        sa.Column('role', sa.String(length=16), nullable=False),
        sa.Column('content', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['session_id'], ['sessions.id'], ),
        sa.PrimaryKeyConstraint('id')
    )
    ops.create_index(ops.f('ix_messages_session_id'), 'messages', ['session_id'], unique=False)
    ops.create_index(ops.f('ix_messages_tenant_id'), 'messages', ['tenant_id'], unique=False)
    ops.create_table('model_artifacts',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('model_version_id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('env', sa.String(length=16), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('artifact_type', sa.String(length=32), nullable=False),
        sa.Column('artifact_uri', sa.String(length=512), nullable=False),
        sa.Column('content_hash', sa.String(length=128), nullable=False),
        sa.Column('size_bytes', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('metadata_json', sa.JSON(), nullable=False),
        sa.Column('lineage', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("status IN ('pending','verified','revoked')", name='ck_model_artifacts_status'),
        sa.CheckConstraint('length(trim(artifact_uri)) > 0', name='ck_model_artifacts_uri_required'),
        sa.CheckConstraint('length(trim(content_hash)) > 0', name='ck_model_artifacts_hash_required'),
        sa.CheckConstraint('length(trim(env)) > 0', name='ck_model_artifacts_env_required'),
        sa.CheckConstraint('length(trim(tenant_id)) > 0', name='ck_model_artifacts_tenant_required'),
        sa.CheckConstraint('size_bytes >= 0', name='ck_model_artifacts_size'),
        sa.CheckConstraint('version >= 1', name='ck_model_artifacts_version_positive'),
        sa.ForeignKeyConstraint(['model_version_id', 'tenant_id', 'env'], ['model_versions.id', 'model_versions.tenant_id', 'model_versions.env'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('model_version_id', 'artifact_uri', name='uq_model_artifacts_version_uri')
    )
    ops.create_index(ops.f('ix_model_artifacts_env'), 'model_artifacts', ['env'], unique=False)
    ops.create_index(ops.f('ix_model_artifacts_model_version_id'), 'model_artifacts', ['model_version_id'], unique=False)
    ops.create_index('ix_model_artifacts_tenant_env', 'model_artifacts', ['tenant_id', 'env'], unique=False)
    ops.create_index(ops.f('ix_model_artifacts_tenant_id'), 'model_artifacts', ['tenant_id'], unique=False)
    ops.create_table('model_benchmarks',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('model_version_id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('env', sa.String(length=16), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('benchmark_name', sa.String(length=128), nullable=False),
        sa.Column('metric_name', sa.String(length=64), nullable=False),
        sa.Column('score', sa.Float(), nullable=False),
        sa.Column('threshold', sa.Float(), nullable=True),
        sa.Column('eval_suite_id', sa.String(length=36), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('evidence', sa.JSON(), nullable=False),
        sa.Column('lineage', sa.JSON(), nullable=False),
        sa.Column('evaluated_at', sa.DateTime(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("status IN ('pending','passed','failed')", name='ck_model_benchmarks_status'),
        sa.CheckConstraint('length(trim(benchmark_name)) > 0', name='ck_model_benchmarks_name_required'),
        sa.CheckConstraint('length(trim(env)) > 0', name='ck_model_benchmarks_env_required'),
        sa.CheckConstraint('length(trim(metric_name)) > 0', name='ck_model_benchmarks_metric_required'),
        sa.CheckConstraint('length(trim(tenant_id)) > 0', name='ck_model_benchmarks_tenant_required'),
        sa.CheckConstraint('score >= 0', name='ck_model_benchmarks_score'),
        sa.CheckConstraint('version >= 1', name='ck_model_benchmarks_version_positive'),
        sa.ForeignKeyConstraint(['model_version_id', 'tenant_id', 'env'], ['model_versions.id', 'model_versions.tenant_id', 'model_versions.env'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('model_version_id', 'benchmark_name', 'metric_name', name='uq_model_benchmarks_version_metric')
    )
    ops.create_index(ops.f('ix_model_benchmarks_env'), 'model_benchmarks', ['env'], unique=False)
    ops.create_index(ops.f('ix_model_benchmarks_model_version_id'), 'model_benchmarks', ['model_version_id'], unique=False)
    ops.create_index('ix_model_benchmarks_tenant_env', 'model_benchmarks', ['tenant_id', 'env'], unique=False)
    ops.create_index(ops.f('ix_model_benchmarks_tenant_id'), 'model_benchmarks', ['tenant_id'], unique=False)
    ops.create_table('model_capabilities',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('model_version_id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('env', sa.String(length=16), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('capability', sa.String(length=64), nullable=False),
        sa.Column('input_schema', sa.JSON(), nullable=False),
        sa.Column('output_schema', sa.JSON(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('lineage', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("status IN ('active','deprecated')", name='ck_model_capabilities_status'),
        sa.CheckConstraint('length(trim(capability)) > 0', name='ck_model_capabilities_capability_required'),
        sa.CheckConstraint('length(trim(env)) > 0', name='ck_model_capabilities_env_required'),
        sa.CheckConstraint('length(trim(tenant_id)) > 0', name='ck_model_capabilities_tenant_required'),
        sa.CheckConstraint('version >= 1', name='ck_model_capabilities_version_positive'),
        sa.ForeignKeyConstraint(['model_version_id', 'tenant_id', 'env'], ['model_versions.id', 'model_versions.tenant_id', 'model_versions.env'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('model_version_id', 'capability', name='uq_model_capabilities_version_capability')
    )
    ops.create_index(ops.f('ix_model_capabilities_env'), 'model_capabilities', ['env'], unique=False)
    ops.create_index(ops.f('ix_model_capabilities_model_version_id'), 'model_capabilities', ['model_version_id'], unique=False)
    ops.create_index('ix_model_capabilities_tenant_env', 'model_capabilities', ['tenant_id', 'env'], unique=False)
    ops.create_index(ops.f('ix_model_capabilities_tenant_id'), 'model_capabilities', ['tenant_id'], unique=False)
    ops.create_table('model_costs',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('model_version_id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('env', sa.String(length=16), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('currency', sa.String(length=8), nullable=False),
        sa.Column('unit', sa.String(length=32), nullable=False),
        sa.Column('input_cost', sa.Float(), nullable=False),
        sa.Column('output_cost', sa.Float(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('effective_from', sa.DateTime(), nullable=False),
        sa.Column('effective_to', sa.DateTime(), nullable=True),
        sa.Column('lineage', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("status IN ('active','expired')", name='ck_model_costs_status'),
        sa.CheckConstraint('input_cost >= 0 AND output_cost >= 0', name='ck_model_costs_nonnegative'),
        sa.CheckConstraint('length(trim(env)) > 0', name='ck_model_costs_env_required'),
        sa.CheckConstraint('length(trim(tenant_id)) > 0', name='ck_model_costs_tenant_required'),
        sa.CheckConstraint('version >= 1', name='ck_model_costs_version_positive'),
        sa.ForeignKeyConstraint(['model_version_id', 'tenant_id', 'env'], ['model_versions.id', 'model_versions.tenant_id', 'model_versions.env'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('model_version_id', 'currency', 'unit', name='uq_model_costs_version_currency_unit')
    )
    ops.create_index(ops.f('ix_model_costs_env'), 'model_costs', ['env'], unique=False)
    ops.create_index(ops.f('ix_model_costs_model_version_id'), 'model_costs', ['model_version_id'], unique=False)
    ops.create_index('ix_model_costs_tenant_env', 'model_costs', ['tenant_id', 'env'], unique=False)
    ops.create_index(ops.f('ix_model_costs_tenant_id'), 'model_costs', ['tenant_id'], unique=False)
    ops.create_table('model_deployments',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('model_version_id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('env', sa.String(length=16), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(length=128), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('endpoint_uri', sa.String(length=512), nullable=False),
        sa.Column('routing_weight', sa.Float(), nullable=False),
        sa.Column('canary_percent', sa.Float(), nullable=False),
        sa.Column('lineage', sa.JSON(), nullable=False),
        sa.Column('metadata_json', sa.JSON(), nullable=False),
        sa.Column('created_by', sa.String(length=36), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.Column('retired_at', sa.DateTime(), nullable=True),
        sa.CheckConstraint("status IN ('registered','evaluated','shadow','canary','serving','retired')", name='ck_model_deployments_status'),
        sa.CheckConstraint('canary_percent >= 0 AND canary_percent <= 100', name='ck_model_deployments_canary_percent'),
        sa.CheckConstraint('length(trim(env)) > 0', name='ck_model_deployments_env_required'),
        sa.CheckConstraint('length(trim(name)) > 0', name='ck_model_deployments_name_required'),
        sa.CheckConstraint('length(trim(tenant_id)) > 0', name='ck_model_deployments_tenant_required'),
        sa.CheckConstraint('routing_weight >= 0 AND routing_weight <= 1', name='ck_model_deployments_routing_weight'),
        sa.CheckConstraint('version >= 1', name='ck_model_deployments_version_positive'),
        sa.ForeignKeyConstraint(['model_version_id', 'tenant_id', 'env'], ['model_versions.id', 'model_versions.tenant_id', 'model_versions.env'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('tenant_id', 'env', 'name', 'version', name='uq_model_deployments_tenant_env_name_version')
    )
    ops.create_index(ops.f('ix_model_deployments_env'), 'model_deployments', ['env'], unique=False)
    ops.create_index(ops.f('ix_model_deployments_model_version_id'), 'model_deployments', ['model_version_id'], unique=False)
    ops.create_index('ix_model_deployments_tenant_env_status', 'model_deployments', ['tenant_id', 'env', 'status'], unique=False)
    ops.create_index(ops.f('ix_model_deployments_tenant_id'), 'model_deployments', ['tenant_id'], unique=False)
    ops.create_table('runs',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('session_id', sa.String(length=36), nullable=False),
        sa.Column('user_id', sa.String(length=36), nullable=False),
        sa.Column('application_id', sa.String(length=128), nullable=False),
        sa.Column('invocation_id', sa.String(length=36), nullable=True),
        sa.Column('dispatch_generation', sa.Integer(), server_default='0', nullable=False),
        sa.Column('execution_mode', sa.Enum('interactive', 'delegation', name='runexecutionmode', native_enum=False), server_default='interactive', nullable=False),
        sa.Column('input_payload', sa.JSON(), server_default='{}', nullable=False),
        sa.Column('output_payload', sa.JSON(), server_default='{}', nullable=False),
        sa.Column('status', sa.Enum('queued', 'running', 'awaiting_approval', 'paused', 'waiting_children', 'completed', 'failed', 'cancelled', name='runstatus'), nullable=False),
        sa.Column('status_reason', sa.Text(), nullable=False),
        sa.Column('agent_config', sa.JSON(), nullable=False),
        sa.Column('error', sa.Text(), nullable=False),
        sa.Column('usage', sa.JSON(), nullable=False),
        sa.Column('trace_id', sa.String(length=64), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.Column('started_at', sa.DateTime(), nullable=True),
        sa.Column('paused_at', sa.DateTime(), nullable=True),
        sa.Column('finished_at', sa.DateTime(), nullable=True),
        sa.CheckConstraint("execution_mode IN ('interactive', 'delegation')", name='ck_runs_execution_mode'),
        sa.ForeignKeyConstraint(['session_id'], ['sessions.id'], ),
        sa.PrimaryKeyConstraint('id')
    )
    ops.create_index(ops.f('ix_runs_application_id'), 'runs', ['application_id'], unique=False)
    ops.create_index(ops.f('ix_runs_session_id'), 'runs', ['session_id'], unique=False)
    ops.create_index(ops.f('ix_runs_tenant_id'), 'runs', ['tenant_id'], unique=False)
    ops.create_table('training_runs',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('training_job_id', sa.String(length=36), nullable=False),
        sa.Column('training_config_id', sa.String(length=36), nullable=False),
        sa.Column('model_version_id', sa.String(length=36), nullable=True),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('env', sa.String(length=8), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('base_model', sa.String(length=256), nullable=False),
        sa.Column('dataset_version_id', sa.String(length=36), nullable=False),
        sa.Column('seed', sa.Integer(), nullable=False),
        sa.Column('checkpoint_id', sa.String(length=36), nullable=False),
        sa.Column('metrics', sa.JSON(), nullable=False),
        sa.Column('code_version', sa.String(length=256), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('lineage', sa.JSON(), nullable=False),
        sa.Column('started_at', sa.DateTime(), nullable=True),
        sa.Column('finished_at', sa.DateTime(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("env IN ('sim','prod')", name='ck_training_runs_env'),
        sa.CheckConstraint("status IN ('queued','running','succeeded','failed','cancelled')", name='ck_training_runs_status'),
        sa.CheckConstraint('length(trim(tenant_id)) > 0', name='ck_training_runs_tenant_required'),
        sa.CheckConstraint('seed >= 0', name='ck_training_runs_seed'),
        sa.CheckConstraint('version >= 1', name='ck_training_runs_version'),
        sa.ForeignKeyConstraint(['model_version_id', 'tenant_id', 'env'], ['model_versions.id', 'model_versions.tenant_id', 'model_versions.env'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['training_config_id', 'tenant_id', 'env'], ['training_configs.id', 'training_configs.tenant_id', 'training_configs.env'], ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['training_job_id', 'tenant_id', 'env'], ['training_jobs.id', 'training_jobs.tenant_id', 'training_jobs.env'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('id', 'tenant_id', 'env', name='uq_training_runs_id_tenant_env'),
        sa.UniqueConstraint('training_job_id', 'version', name='uq_training_runs_job_version')
    )
    ops.create_index(ops.f('ix_training_runs_env'), 'training_runs', ['env'], unique=False)
    ops.create_index(ops.f('ix_training_runs_model_version_id'), 'training_runs', ['model_version_id'], unique=False)
    ops.create_index('ix_training_runs_tenant_env_status', 'training_runs', ['tenant_id', 'env', 'status'], unique=False)
    ops.create_index(ops.f('ix_training_runs_tenant_id'), 'training_runs', ['tenant_id'], unique=False)
    ops.create_index(ops.f('ix_training_runs_training_config_id'), 'training_runs', ['training_config_id'], unique=False)
    ops.create_index(ops.f('ix_training_runs_training_job_id'), 'training_runs', ['training_job_id'], unique=False)
    ops.create_table('preference_pairs',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('pair_key', sa.String(length=160), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('chosen_decision_id', sa.String(length=36), nullable=True),
        sa.Column('chosen_snapshot', sa.JSON(), nullable=True),
        sa.Column('chosen_source', sa.String(length=32), nullable=False),
        sa.Column('rejected_decision_id', sa.String(length=36), nullable=False),
        sa.Column('rejected_snapshot', sa.JSON(), nullable=False),
        sa.Column('rejected_source', sa.String(length=32), nullable=False),
        sa.Column('consent_scope', sa.String(length=24), nullable=False),
        sa.Column('source', sa.String(length=32), nullable=False),
        sa.Column('origin_case_id', sa.String(length=36), nullable=True),
        sa.Column('origin_task_id', sa.String(length=36), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['origin_case_id'], ['eval_registry_cases.id'], ),
        sa.ForeignKeyConstraint(['origin_task_id'], ['annotation_tasks.id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('tenant_id', 'pair_key', name='uq_preference_pairs_tenant_key')
    )
    ops.create_index(ops.f('ix_preference_pairs_chosen_decision_id'), 'preference_pairs', ['chosen_decision_id'], unique=False)
    ops.create_index(ops.f('ix_preference_pairs_rejected_decision_id'), 'preference_pairs', ['rejected_decision_id'], unique=False)
    ops.create_index(ops.f('ix_preference_pairs_tenant_id'), 'preference_pairs', ['tenant_id'], unique=False)
    ops.create_index('ix_preference_pairs_tenant_source', 'preference_pairs', ['tenant_id', 'source'], unique=False)
    ops.create_index('ix_preference_pairs_tenant_status', 'preference_pairs', ['tenant_id', 'status'], unique=False)
    ops.create_table('training_artifacts',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('training_run_id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('env', sa.String(length=8), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('artifact_type', sa.String(length=32), nullable=False),
        sa.Column('artifact_uri', sa.String(length=512), nullable=False),
        sa.Column('content_hash', sa.String(length=128), nullable=False),
        sa.Column('size_bytes', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('metadata_json', sa.JSON(), nullable=False),
        sa.Column('lineage', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("env IN ('sim','prod')", name='ck_training_artifacts_env'),
        sa.CheckConstraint("status IN ('pending','verified','revoked')", name='ck_training_artifacts_status'),
        sa.CheckConstraint('length(trim(artifact_uri)) > 0', name='ck_training_artifacts_uri'),
        sa.CheckConstraint('length(trim(content_hash)) > 0', name='ck_training_artifacts_hash'),
        sa.CheckConstraint('length(trim(tenant_id)) > 0', name='ck_training_artifacts_tenant_required'),
        sa.CheckConstraint('size_bytes >= 0', name='ck_training_artifacts_size'),
        sa.CheckConstraint('version >= 1', name='ck_training_artifacts_version'),
        sa.ForeignKeyConstraint(['training_run_id', 'tenant_id', 'env'], ['training_runs.id', 'training_runs.tenant_id', 'training_runs.env'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('training_run_id', 'artifact_uri', 'version', name='uq_training_artifacts_run_uri_version')
    )
    ops.create_index(ops.f('ix_training_artifacts_env'), 'training_artifacts', ['env'], unique=False)
    ops.create_index('ix_training_artifacts_tenant_env', 'training_artifacts', ['tenant_id', 'env'], unique=False)
    ops.create_index(ops.f('ix_training_artifacts_tenant_id'), 'training_artifacts', ['tenant_id'], unique=False)
    ops.create_index(ops.f('ix_training_artifacts_training_run_id'), 'training_artifacts', ['training_run_id'], unique=False)
    ops.create_table('training_checkpoints',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('training_run_id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('env', sa.String(length=8), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('step', sa.Integer(), nullable=False),
        sa.Column('artifact_uri', sa.String(length=512), nullable=False),
        sa.Column('content_hash', sa.String(length=128), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('metrics', sa.JSON(), nullable=False),
        sa.Column('lineage', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("env IN ('sim','prod')", name='ck_training_checkpoints_env'),
        sa.CheckConstraint("status IN ('pending','verified','revoked')", name='ck_training_checkpoints_status'),
        sa.CheckConstraint('length(trim(tenant_id)) > 0', name='ck_training_checkpoints_tenant_required'),
        sa.CheckConstraint('step >= 0', name='ck_training_checkpoints_step'),
        sa.CheckConstraint('version >= 1', name='ck_training_checkpoints_version'),
        sa.ForeignKeyConstraint(['training_run_id', 'tenant_id', 'env'], ['training_runs.id', 'training_runs.tenant_id', 'training_runs.env'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('training_run_id', 'step', 'version', name='uq_training_checkpoints_run_step_version')
    )
    ops.create_index(ops.f('ix_training_checkpoints_env'), 'training_checkpoints', ['env'], unique=False)
    ops.create_index('ix_training_checkpoints_tenant_env', 'training_checkpoints', ['tenant_id', 'env'], unique=False)
    ops.create_index(ops.f('ix_training_checkpoints_tenant_id'), 'training_checkpoints', ['tenant_id'], unique=False)
    ops.create_index(ops.f('ix_training_checkpoints_training_run_id'), 'training_checkpoints', ['training_run_id'], unique=False)
    ops.create_table('training_metrics',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('training_run_id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('env', sa.String(length=8), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(length=128), nullable=False),
        sa.Column('value', sa.Float(), nullable=False),
        sa.Column('step', sa.Integer(), nullable=False),
        sa.Column('metric_json', sa.JSON(), nullable=False),
        sa.Column('lineage', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("env IN ('sim','prod')", name='ck_training_metrics_env'),
        sa.CheckConstraint('length(trim(tenant_id)) > 0', name='ck_training_metrics_tenant_required'),
        sa.CheckConstraint('step >= 0', name='ck_training_metrics_step'),
        sa.CheckConstraint('value = value', name='ck_training_metrics_finite'),
        sa.CheckConstraint('version >= 1', name='ck_training_metrics_version'),
        sa.ForeignKeyConstraint(['training_run_id', 'tenant_id', 'env'], ['training_runs.id', 'training_runs.tenant_id', 'training_runs.env'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('training_run_id', 'name', 'step', 'version', name='uq_training_metrics_run_name_step_version')
    )
    ops.create_index(ops.f('ix_training_metrics_env'), 'training_metrics', ['env'], unique=False)
    ops.create_index('ix_training_metrics_tenant_env', 'training_metrics', ['tenant_id', 'env'], unique=False)
    ops.create_index(ops.f('ix_training_metrics_tenant_id'), 'training_metrics', ['tenant_id'], unique=False)
    ops.create_index(ops.f('ix_training_metrics_training_run_id'), 'training_metrics', ['training_run_id'], unique=False)

class _FrozenSchema:
    """Static metadata for auditing; migrations execute the same frozen ops."""

    metadata = sa.MetaData()

    @staticmethod
    def f(name):
        return sa.sql.elements.conv(name)

    @classmethod
    def create_table(cls, name, *items, **kwargs):
        return sa.Table(name, cls.metadata, *items, **kwargs)

    @classmethod
    def create_index(cls, name, table_name, columns, **kwargs):
        table = cls.metadata.tables[table_name]
        return sa.Index(name, *(table.c[column] if isinstance(column, str)
                               else column for column in columns), **kwargs)


# This compatibility surface is frozen local metadata, never runtime Base.
Base = _FrozenSchema
_create_schema(Base)


def _schema_digest() -> str:
    snapshot = [
        {
            "table": table.name,
            "columns": [
                (column.name, str(column.type), column.nullable,
                 tuple(sorted(str(fk.target_fullname)
                              for fk in column.foreign_keys)))
                for column in table.columns
            ],
            "indexes": [
                (index.name, index.unique,
                 tuple(column.name for column in index.columns))
                for index in sorted(table.indexes, key=lambda item: item.name)
            ],
            "constraints": sorted(
                (type(constraint).__name__, constraint.name or "")
                for constraint in table.constraints
            ),
        }
        for table in sorted(Base.metadata.tables.values(), key=lambda item: item.name)
    ]
    return hashlib.sha256(
        json.dumps(snapshot, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    objects = (set(inspector.get_table_names()) - {"alembic_version"}
               | set(inspector.get_view_names()))
    if bind.dialect.name == "postgresql":
        objects |= set(inspector.get_sequence_names())
    if objects:
        raise RuntimeError(
            "Thor baseline requires an empty database; legacy adoption needs "
            "a verified copy/reconciliation plan; existing objects: "
            + ", ".join(sorted(objects)[:10]))
    _create_schema(Operations(MigrationContext.configure(bind)))
    if bind.dialect.name == "postgresql":
        op.execute(RLS_SQL)


def downgrade() -> None:
    raise RuntimeError(
        "Thor baseline downgrade may destroy user and Agent data; refusing")
