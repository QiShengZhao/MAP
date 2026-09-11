"""Add tenant-scoped CRM accounts, deals, and immutable stage history."""
from typing import Sequence, Union
import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect
from thor_platform.db import RLS_SQL

revision: str = "0159"
down_revision: Union[str, None] = "0158"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OWNERSHIP_TABLE = "_alembic_owned_objects_0159"


def _ensure_ownership_table(bind) -> None:
    if OWNERSHIP_TABLE not in inspect(bind).get_table_names():
        op.create_table(
            OWNERSHIP_TABLE,
            sa.Column("revision", sa.String(16), nullable=False),
            sa.Column("object_type", sa.String(16), nullable=False),
            sa.Column("object_name", sa.String(128), nullable=False),
            sa.PrimaryKeyConstraint("revision", "object_type", "object_name"),
        )


def _record_owned(bind, object_type: str, object_name: str) -> None:
    ownership = sa.table(
        OWNERSHIP_TABLE,
        sa.column("revision", sa.String(16)),
        sa.column("object_type", sa.String(16)),
        sa.column("object_name", sa.String(128)),
    )
    bind.execute(ownership.insert().values(
        revision=revision, object_type=object_type, object_name=object_name))

def upgrade() -> None:
    bind = op.get_bind()
    _ensure_ownership_table(bind)
    inspector = inspect(bind)
    if not inspector.has_table("crm_accounts"):
        op.create_table("crm_accounts",
            sa.Column("id", sa.String(36), primary_key=True), sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("name", sa.String(160), nullable=False, server_default=""), sa.Column("domain", sa.String(255), nullable=False, server_default=""),
            sa.Column("industry", sa.String(96), nullable=False, server_default=""), sa.Column("country", sa.String(64), nullable=False, server_default=""),
            sa.Column("owner_id", sa.String(36), nullable=False, server_default=""), sa.Column("note", sa.Text(), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")), sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.UniqueConstraint("tenant_id", "name", name="uq_crm_accounts_tenant_name"))
        op.create_index("ix_crm_accounts_tenant_id", "crm_accounts", ["tenant_id"])
        op.create_index("ix_crm_accounts_tenant_owner", "crm_accounts", ["tenant_id", "owner_id"])
        _record_owned(bind, "table", "crm_accounts")
    if not inspect(bind).has_table("crm_deals"):
        op.create_table("crm_deals",
            sa.Column("id", sa.String(36), primary_key=True), sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("account_id", sa.String(36), nullable=False, server_default=""), sa.Column("contact_id", sa.String(36), nullable=False, server_default=""),
            sa.Column("name", sa.String(200), nullable=False, server_default=""), sa.Column("stage", sa.String(32), nullable=False, server_default="qualification"),
            sa.Column("amount_cents", sa.Integer(), nullable=False, server_default="0"), sa.Column("currency", sa.String(8), nullable=False, server_default="USD"),
            sa.Column("probability_bps", sa.Integer(), nullable=False, server_default="0"), sa.Column("forecast_category", sa.String(16), nullable=False, server_default="pipeline"),
            sa.Column("expected_close_at", sa.DateTime(), nullable=True), sa.Column("outcome_reason", sa.String(255), nullable=False, server_default=""),
            sa.Column("owner_id", sa.String(36), nullable=False, server_default=""), sa.Column("note", sa.Text(), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")), sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")))
        for name, cols in [("tenant", ["tenant_id"]), ("stage", ["tenant_id", "stage"]), ("owner", ["tenant_id", "owner_id"]), ("account", ["account_id"]), ("contact", ["contact_id"])]:
            op.create_index(f"ix_crm_deals_{name}", "crm_deals", cols)
        _record_owned(bind, "table", "crm_deals")
    else:
        columns = {c["name"] for c in inspect(bind).get_columns("crm_deals")}
        if "probability_bps" not in columns:
            op.add_column("crm_deals", sa.Column("probability_bps", sa.Integer(), nullable=False, server_default="0"))
            _record_owned(bind, "column", "crm_deals.probability_bps")
        if "forecast_category" not in columns:
            op.add_column("crm_deals", sa.Column("forecast_category", sa.String(16), nullable=False, server_default="pipeline"))
            _record_owned(bind, "column", "crm_deals.forecast_category")
    if not inspect(bind).has_table("crm_deal_stage_history"):
        op.create_table("crm_deal_stage_history",
            sa.Column("id", sa.String(36), primary_key=True), sa.Column("tenant_id", sa.String(36), nullable=False), sa.Column("deal_id", sa.String(36), nullable=False),
            sa.Column("from_stage", sa.String(32), nullable=False, server_default=""), sa.Column("to_stage", sa.String(32), nullable=False, server_default=""),
            sa.Column("changed_by", sa.String(36), nullable=False, server_default=""), sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")))
        op.create_index("ix_crm_deal_stage_history_tenant_id", "crm_deal_stage_history", ["tenant_id"])
        op.create_index("ix_crm_deal_stage_history_tenant_deal", "crm_deal_stage_history", ["tenant_id", "deal_id"])
        _record_owned(bind, "table", "crm_deal_stage_history")
    # Existing installations may already have the base contact table.
    if inspect(bind).has_table("crm_contacts"):
        columns = {c["name"] for c in inspect(bind).get_columns("crm_contacts")}
        for name, typ in [("account_id", sa.String(36)), ("lead_source", sa.String(48)), ("owner_id", sa.String(36)), ("lifecycle_stage", sa.String(32))]:
            if name not in columns:
                op.add_column("crm_contacts", sa.Column(name, typ, nullable=False, server_default="" if name != "lifecycle_stage" else "lead"))
                _record_owned(bind, "column", f"crm_contacts.{name}")
        indexes = {index["name"] for index in inspect(bind).get_indexes(
            "crm_contacts")}
        for name, col in [("account", "account_id"), ("owner", "owner_id"), ("lifecycle", "lifecycle_stage")]:
            index_name = f"ix_crm_contacts_{name}"
            if index_name not in indexes:
                op.create_index(index_name, "crm_contacts", [col])
                _record_owned(bind, "index", index_name)
    if bind.dialect.name == "postgresql":
        op.execute(RLS_SQL)

def downgrade() -> None:
    bind = op.get_bind()
    if OWNERSHIP_TABLE not in inspect(bind).get_table_names():
        # Older installations that applied the pre-ownership migration fail
        # closed: preserving possibly pre-existing CRM data is safer than an
        # unprovable destructive rollback.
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
    if inspect(bind).has_table("crm_contacts"):
        indexes = {index["name"] for index in inspect(bind).get_indexes(
            "crm_contacts")}
        for index_name in ("ix_crm_contacts_lifecycle",
                           "ix_crm_contacts_owner",
                           "ix_crm_contacts_account"):
            if ("index", index_name) in owned and index_name in indexes:
                op.drop_index(index_name, table_name="crm_contacts")
        columns = {column["name"] for column in inspect(bind).get_columns(
            "crm_contacts")}
        for column_name in ("lifecycle_stage", "owner_id", "lead_source",
                            "account_id"):
            if (("column", f"crm_contacts.{column_name}") in owned
                    and column_name in columns):
                op.drop_column("crm_contacts", column_name)
    if (("table", "crm_deal_stage_history") in owned
            and inspect(bind).has_table("crm_deal_stage_history")):
        op.drop_table("crm_deal_stage_history")
    if (("table", "crm_deals") in owned
            and inspect(bind).has_table("crm_deals")):
        op.drop_table("crm_deals")
    elif inspect(bind).has_table("crm_deals"):
        columns = {column["name"] for column in inspect(bind).get_columns(
            "crm_deals")}
        for column_name in ("forecast_category", "probability_bps"):
            if (("column", f"crm_deals.{column_name}") in owned
                    and column_name in columns):
                op.drop_column("crm_deals", column_name)
    if (("table", "crm_accounts") in owned
            and inspect(bind).has_table("crm_accounts")):
        op.drop_table("crm_accounts")
    bind.execute(ownership.delete().where(ownership.c.revision == revision))
    if not list(bind.execute(sa.select(ownership.c.revision).limit(1))):
        op.drop_table(OWNERSHIP_TABLE)
