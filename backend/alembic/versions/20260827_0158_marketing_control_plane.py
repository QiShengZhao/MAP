"""ERP marketing segments, campaigns, flows and delivery ledger."""
from typing import Sequence, Union
import sqlalchemy as sa
from alembic import op

revision: str = "0158"
down_revision: Union[str, None] = "0157"
branch_labels: Union[str, Sequence[str], None] = None
depends_on = None

OWNERSHIP_TABLE = "_alembic_owned_objects_0158"


def _ensure_ownership_table(bind):
    if OWNERSHIP_TABLE not in sa.inspect(bind).get_table_names():
        op.create_table(
            OWNERSHIP_TABLE,
            sa.Column("revision", sa.String(16), nullable=False),
            sa.Column("object_type", sa.String(16), nullable=False),
            sa.Column("object_name", sa.String(128), nullable=False),
            sa.PrimaryKeyConstraint("revision", "object_type", "object_name"),
        )


def _record_owned(bind, object_type, object_name):
    ownership = sa.table(
        OWNERSHIP_TABLE,
        sa.column("revision", sa.String(16)),
        sa.column("object_type", sa.String(16)),
        sa.column("object_name", sa.String(128)),
    )
    bind.execute(ownership.insert().values(
        revision=revision, object_type=object_type, object_name=object_name))

def upgrade():
    b = op.get_bind()
    _ensure_ownership_table(b)
    insp = sa.inspect(b)
    tables = {
      "erp_marketing_segments": [sa.Column("id",sa.String(36),primary_key=True),sa.Column("tenant_id",sa.String(36),nullable=False),sa.Column("name",sa.String(128),nullable=False),sa.Column("description",sa.Text,server_default=""),sa.Column("rules",sa.JSON,nullable=False),sa.Column("status",sa.String(16),server_default="active"),sa.Column("created_at",sa.DateTime,nullable=False),sa.Column("updated_at",sa.DateTime,nullable=False),sa.UniqueConstraint("tenant_id","name",name="uq_erp_marketing_segments_tenant_name")],
      "erp_marketing_campaigns": [sa.Column("id",sa.String(36),primary_key=True),sa.Column("tenant_id",sa.String(36),nullable=False),sa.Column("name",sa.String(160),nullable=False),sa.Column("goal",sa.String(32),server_default="conversion"),sa.Column("channel",sa.String(24),server_default="email"),sa.Column("budget_cents",sa.Integer,server_default="0"),sa.Column("audience_version",sa.Integer,nullable=False,server_default="1"),sa.Column("status",sa.String(20),server_default="draft"),sa.Column("starts_at",sa.DateTime),sa.Column("ends_at",sa.DateTime),sa.Column("segment_id",sa.String(36),server_default=""),sa.Column("coupon_code",sa.String(80),server_default=""),sa.Column("utm",sa.JSON,nullable=False),sa.Column("created_at",sa.DateTime,nullable=False),sa.Column("updated_at",sa.DateTime,nullable=False)],
      "erp_marketing_flows": [sa.Column("id",sa.String(36),primary_key=True),sa.Column("tenant_id",sa.String(36),nullable=False),sa.Column("name",sa.String(160),nullable=False),sa.Column("trigger",sa.String(32),server_default="welcome"),sa.Column("steps",sa.JSON,nullable=False),sa.Column("status",sa.String(20),server_default="draft"),sa.Column("created_at",sa.DateTime,nullable=False),sa.Column("updated_at",sa.DateTime,nullable=False),sa.UniqueConstraint("tenant_id","name",name="uq_erp_marketing_flows_tenant_name")],
      "erp_marketing_flow_enrollments": [sa.Column("id",sa.String(36),primary_key=True),sa.Column("tenant_id",sa.String(36),nullable=False),sa.Column("flow_id",sa.String(36),nullable=False),sa.Column("contact_id",sa.String(36),nullable=False),sa.Column("status",sa.String(20),server_default="active"),sa.Column("current_step",sa.Integer,server_default="0"),sa.Column("next_run_at",sa.DateTime,nullable=False),sa.Column("idempotency_key",sa.String(160),nullable=False),sa.Column("attempts",sa.Integer,nullable=False,server_default="0"),sa.Column("last_error",sa.Text,nullable=False,server_default=""),sa.Column("created_at",sa.DateTime,nullable=False),sa.Column("updated_at",sa.DateTime,nullable=False),sa.UniqueConstraint("tenant_id","idempotency_key",name="uq_mkt_enrollment_key")],
      "erp_marketing_deliveries": [sa.Column("id",sa.String(36),primary_key=True),sa.Column("tenant_id",sa.String(36),nullable=False),sa.Column("campaign_id",sa.String(36),server_default=""),sa.Column("flow_id",sa.String(36),server_default=""),sa.Column("enrollment_id",sa.String(36),server_default=""),sa.Column("contact_id",sa.String(36),nullable=False),sa.Column("channel",sa.String(24),server_default="email"),sa.Column("action",sa.String(24),server_default="send"),sa.Column("status",sa.String(24),server_default="dry_run"),sa.Column("idempotency_key",sa.String(160),nullable=False),sa.Column("provider",sa.String(32),server_default="internal_no_send"),sa.Column("payload",sa.JSON,nullable=False),sa.Column("consent_snapshot",sa.JSON,nullable=False),sa.Column("created_at",sa.DateTime,nullable=False),sa.UniqueConstraint("tenant_id","idempotency_key",name="uq_mkt_delivery_key")],
      "erp_marketing_events": [sa.Column("id",sa.String(36),primary_key=True),sa.Column("tenant_id",sa.String(36),nullable=False),sa.Column("event_type",sa.String(48),nullable=False),sa.Column("customer_id",sa.String(36),server_default=""),sa.Column("contact_id",sa.String(36),server_default=""),sa.Column("session_id",sa.String(64),server_default=""),sa.Column("order_id",sa.String(36),server_default=""),sa.Column("campaign_id",sa.String(36),server_default=""),sa.Column("event_key",sa.String(160),nullable=False),sa.Column("properties",sa.JSON,nullable=False),sa.Column("occurred_at",sa.DateTime,nullable=False),sa.Column("created_at",sa.DateTime,nullable=False),sa.UniqueConstraint("tenant_id","event_key",name="uq_erp_mkt_event_key")],
      "erp_marketing_consents": [sa.Column("id",sa.String(36),primary_key=True),sa.Column("tenant_id",sa.String(36),nullable=False),sa.Column("contact_id",sa.String(36),nullable=False),sa.Column("channel",sa.String(24),server_default="email"),sa.Column("status",sa.String(20),server_default="subscribed"),sa.Column("source",sa.String(80),server_default=""),sa.Column("changed_at",sa.DateTime,nullable=False),sa.UniqueConstraint("tenant_id","contact_id","channel",name="uq_erp_marketing_consents_contact_channel")],
      "erp_marketing_consent_history": [sa.Column("id",sa.String(36),primary_key=True),sa.Column("tenant_id",sa.String(36),nullable=False),sa.Column("contact_id",sa.String(36),nullable=False),sa.Column("channel",sa.String(24),server_default="email"),sa.Column("status",sa.String(20),nullable=False),sa.Column("source",sa.String(80),server_default=""),sa.Column("changed_at",sa.DateTime,nullable=False)],
    }
    for name, cols in tables.items():
        if not insp.has_table(name):
            op.create_table(name, *cols)
            _record_owned(b, "table", name)
        index_name = "ix_%s_tenant" % name
        existing_indexes = {index["name"] for index in
                            sa.inspect(b).get_indexes(name)}
        if index_name not in existing_indexes:
            op.create_index(index_name, name, ["tenant_id"])
            _record_owned(b, "index", index_name)
    extra_indexes = (
      ("ix_erp_mkt_campaign_tenant_status","erp_marketing_campaigns",["tenant_id","status"]),
      ("ix_erp_mkt_event_tenant_type","erp_marketing_events",["tenant_id","event_type"]),
      ("ix_erp_mkt_enrollment_due","erp_marketing_flow_enrollments",["tenant_id","status","next_run_at"]),
      ("ix_erp_mkt_delivery_status","erp_marketing_deliveries",["tenant_id","status"]),
      ("ix_erp_mkt_delivery_campaign","erp_marketing_deliveries",["tenant_id","campaign_id"]),
      ("ix_erp_mkt_consent_contact","erp_marketing_consents",["tenant_id","contact_id"]),
      ("ix_erp_mkt_consent_history_contact","erp_marketing_consent_history",["tenant_id","contact_id","changed_at"]),
    )
    for name, table, cols in extra_indexes:
        existing_indexes = {index["name"] for index in
                            sa.inspect(b).get_indexes(table)}
        if name not in existing_indexes:
            op.create_index(name, table, cols)
            _record_owned(b, "index", name)

def downgrade():
    bind = op.get_bind()
    if OWNERSHIP_TABLE not in sa.inspect(bind).get_table_names():
        return
    ownership = sa.table(
        OWNERSHIP_TABLE,
        sa.column("revision", sa.String(16)),
        sa.column("object_type", sa.String(16)),
        sa.column("object_name", sa.String(128)),
    )
    owned = set(bind.execute(sa.select(
        ownership.c.object_type, ownership.c.object_name).where(
            ownership.c.revision == revision)).all())
    index_tables = {
        "ix_erp_mkt_campaign_tenant_status": "erp_marketing_campaigns",
        "ix_erp_mkt_event_tenant_type": "erp_marketing_events",
        "ix_erp_mkt_enrollment_due": "erp_marketing_flow_enrollments",
        "ix_erp_mkt_delivery_status": "erp_marketing_deliveries",
        "ix_erp_mkt_delivery_campaign": "erp_marketing_deliveries",
        "ix_erp_mkt_consent_contact": "erp_marketing_consents",
        "ix_erp_mkt_consent_history_contact": "erp_marketing_consent_history",
    }
    table_names = (
        "erp_marketing_consent_history", "erp_marketing_consents",
        "erp_marketing_events", "erp_marketing_deliveries",
        "erp_marketing_flow_enrollments", "erp_marketing_flows",
        "erp_marketing_campaigns", "erp_marketing_segments")
    for table in table_names:
        index_tables[f"ix_{table}_tenant"] = table
    existing_tables = set(sa.inspect(bind).get_table_names())
    for index_name, table in index_tables.items():
        if (("index", index_name) in owned and table in existing_tables
                and index_name in {index["name"] for index in
                                   sa.inspect(bind).get_indexes(table)}):
            op.drop_index(index_name, table_name=table)
    for name in table_names:
        if ("table", name) in owned and name in existing_tables:
            op.drop_table(name)
    bind.execute(ownership.delete().where(ownership.c.revision == revision))
    if not list(bind.execute(sa.select(ownership.c.revision).limit(1))):
        op.drop_table(OWNERSHIP_TABLE)
