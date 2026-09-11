"""Add reusable marketing templates and campaign experiment controls."""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from thor_platform.db import RLS_SQL


revision: str = "0162"
down_revision: Union[str, None] = "0161"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OWNERSHIP_TABLE = "_alembic_owned_objects_0162"


def _ensure_ownership_table(bind) -> None:
    if OWNERSHIP_TABLE not in sa.inspect(bind).get_table_names():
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
    inspector = sa.inspect(bind)
    if not inspector.has_table("erp_marketing_templates"):
        op.create_table(
            "erp_marketing_templates",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("name", sa.String(160), nullable=False),
            sa.Column("channel", sa.String(24), nullable=False,
                      server_default="email"),
            sa.Column("subject", sa.String(255), nullable=False,
                      server_default=""),
            sa.Column("content", sa.Text, nullable=False, server_default=""),
            sa.Column("status", sa.String(20), nullable=False,
                      server_default="active"),
            sa.Column("created_at", sa.DateTime, nullable=False),
            sa.Column("updated_at", sa.DateTime, nullable=False),
            sa.UniqueConstraint(
                "tenant_id", "name",
                name="uq_erp_marketing_templates_tenant_name"),
        )
        _record_owned(bind, "table", "erp_marketing_templates")
    inspector = sa.inspect(bind)
    template_indexes = {index["name"] for index in
                        inspector.get_indexes("erp_marketing_templates")}
    if "ix_erp_marketing_templates_tenant" not in template_indexes:
        op.create_index("ix_erp_marketing_templates_tenant",
                        "erp_marketing_templates", ["tenant_id"])
        _record_owned(bind, "index",
                      "ix_erp_marketing_templates_tenant")
    if "ix_erp_marketing_templates_status" not in template_indexes:
        op.create_index("ix_erp_marketing_templates_status",
                        "erp_marketing_templates", ["status"])
        _record_owned(bind, "index",
                      "ix_erp_marketing_templates_status")
    if bind.dialect.name == "postgresql":
        # Re-apply the canonical tenant policy so the new tenant table is
        # protected in PostgreSQL deployments (and existing tables remain
        # consistent after a partial/older migration).
        op.execute(RLS_SQL)

    if not inspector.has_table("erp_marketing_campaigns"):
        return
    columns = {column["name"] for column in
               inspector.get_columns("erp_marketing_campaigns")}
    additions = (
        ("template_id", sa.String(36), ""),
        ("variants", sa.JSON, "[]"),
        ("holdout_bps", sa.Integer, "0"),
        ("frequency_cap_hours", sa.Integer, "0"),
    )
    for name, column_type, default in additions:
        if name not in columns:
            op.add_column("erp_marketing_campaigns",
                          sa.Column(name, column_type, nullable=False,
                                    server_default=default))
            _record_owned(bind, "column",
                          f"erp_marketing_campaigns.{name}")
    indexes = {index["name"] for index in
               sa.inspect(bind).get_indexes("erp_marketing_campaigns")}
    if "ix_erp_marketing_campaigns_template_id" not in indexes:
        op.create_index("ix_erp_marketing_campaigns_template_id",
                        "erp_marketing_campaigns", ["template_id"])
        _record_owned(bind, "index",
                      "ix_erp_marketing_campaigns_template_id")


def downgrade() -> None:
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
    inspector = sa.inspect(bind)
    if inspector.has_table("erp_marketing_campaigns"):
        indexes = {index["name"] for index in
                   inspector.get_indexes("erp_marketing_campaigns")}
        if (("index", "ix_erp_marketing_campaigns_template_id") in owned
                and "ix_erp_marketing_campaigns_template_id" in indexes):
            op.drop_index("ix_erp_marketing_campaigns_template_id",
                          table_name="erp_marketing_campaigns")
        columns = {column["name"] for column in
                   inspector.get_columns("erp_marketing_campaigns")}
        for name in ("frequency_cap_hours", "holdout_bps", "variants",
                     "template_id"):
            if (("column", f"erp_marketing_campaigns.{name}") in owned
                    and name in columns):
                op.drop_column("erp_marketing_campaigns", name)
    if inspector.has_table("erp_marketing_templates"):
        indexes = {index["name"] for index in
                   inspector.get_indexes("erp_marketing_templates")}
        for name in ("ix_erp_marketing_templates_status",
                     "ix_erp_marketing_templates_tenant"):
            if ("index", name) in owned and name in indexes:
                op.drop_index(name, table_name="erp_marketing_templates")
        if ("table", "erp_marketing_templates") in owned:
            op.drop_table("erp_marketing_templates")
    bind.execute(ownership.delete().where(ownership.c.revision == revision))
    if not list(bind.execute(sa.select(ownership.c.revision).limit(1))):
        op.drop_table(OWNERSHIP_TABLE)
