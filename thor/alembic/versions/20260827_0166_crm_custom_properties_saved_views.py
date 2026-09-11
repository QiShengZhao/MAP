"""Add tenant-scoped CRM custom contact properties and saved views."""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from thor_platform.db import RLS_SQL


revision: str = "0166"
down_revision: Union[str, None] = "0165"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OWNERSHIP_TABLE = "_alembic_owned_objects_0166"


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
    owned = sa.table(
        OWNERSHIP_TABLE,
        sa.column("revision", sa.String(16)),
        sa.column("object_type", sa.String(16)),
        sa.column("object_name", sa.String(128)),
    )
    bind.execute(owned.insert().values(
        revision=revision, object_type=object_type, object_name=object_name))


def upgrade() -> None:
    bind = op.get_bind()
    _ensure_ownership_table(bind)
    inspector = sa.inspect(bind)

    if inspector.has_table("crm_contacts"):
        columns = {item["name"] for item in inspector.get_columns("crm_contacts")}
        if "custom_fields" not in columns:
            op.add_column("crm_contacts", sa.Column(
                "custom_fields", sa.JSON(), nullable=False,
                server_default=sa.text("'{}'")))
            _record_owned(bind, "column", "crm_contacts.custom_fields")

    if not inspector.has_table("crm_property_definitions"):
        op.create_table(
            "crm_property_definitions",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("key", sa.String(64), nullable=False),
            sa.Column("name", sa.String(128), nullable=False, server_default=""),
            sa.Column("type", sa.String(16), nullable=False, server_default="text"),
            sa.Column("options", sa.JSON(), nullable=False,
                      server_default=sa.text("'[]'")),
            sa.Column("required", sa.Boolean(), nullable=False,
                      server_default=sa.false()),
            sa.Column("status", sa.String(16), nullable=False,
                      server_default="active"),
            sa.Column("sort", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint(
                "tenant_id", "key",
                name="uq_crm_property_definitions_tenant_key"),
        )
        _record_owned(bind, "table", "crm_property_definitions")
    inspector = sa.inspect(bind)
    property_indexes = {item["name"] for item in inspector.get_indexes(
        "crm_property_definitions")}
    if "ix_crm_property_definitions_tenant" not in property_indexes:
        op.create_index("ix_crm_property_definitions_tenant",
                        "crm_property_definitions", ["tenant_id"])
        _record_owned(bind, "index", "ix_crm_property_definitions_tenant")
    if "ix_crm_property_definitions_tenant_status_sort" not in property_indexes:
        op.create_index("ix_crm_property_definitions_tenant_status_sort",
                        "crm_property_definitions",
                        ["tenant_id", "status", "sort"])
        _record_owned(bind, "index",
                      "ix_crm_property_definitions_tenant_status_sort")

    if not inspector.has_table("crm_saved_views"):
        op.create_table(
            "crm_saved_views",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("filters", sa.JSON(), nullable=False,
                      server_default=sa.text("'{}'")),
            sa.Column("columns", sa.JSON(), nullable=False,
                      server_default=sa.text("'[]'")),
            sa.Column("sort", sa.JSON(), nullable=False,
                      server_default=sa.text("'[]'")),
            sa.Column("status", sa.String(16), nullable=False,
                      server_default="active"),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint(
                "tenant_id", "name", name="uq_crm_saved_views_tenant_name"),
        )
        _record_owned(bind, "table", "crm_saved_views")
    inspector = sa.inspect(bind)
    view_indexes = {item["name"] for item in inspector.get_indexes(
        "crm_saved_views")}
    if "ix_crm_saved_views_tenant" not in view_indexes:
        op.create_index("ix_crm_saved_views_tenant", "crm_saved_views",
                        ["tenant_id"])
        _record_owned(bind, "index", "ix_crm_saved_views_tenant")
    if "ix_crm_saved_views_tenant_status" not in view_indexes:
        op.create_index("ix_crm_saved_views_tenant_status", "crm_saved_views",
                        ["tenant_id", "status"])
        _record_owned(bind, "index", "ix_crm_saved_views_tenant_status")

    if bind.dialect.name == "postgresql":
        op.execute(RLS_SQL)


def downgrade() -> None:
    bind = op.get_bind()
    if OWNERSHIP_TABLE not in sa.inspect(bind).get_table_names():
        return
    owned = sa.table(
        OWNERSHIP_TABLE,
        sa.column("revision", sa.String(16)),
        sa.column("object_type", sa.String(16)),
        sa.column("object_name", sa.String(128)),
    )
    objects = set(bind.execute(sa.select(
        owned.c.object_type, owned.c.object_name).where(
            owned.c.revision == revision)).all())
    inspector = sa.inspect(bind)

    if inspector.has_table("crm_saved_views"):
        indexes = {item["name"] for item in inspector.get_indexes(
            "crm_saved_views")}
        for name in ("ix_crm_saved_views_tenant_status",
                     "ix_crm_saved_views_tenant"):
            if (("index", name) in objects and name in indexes):
                op.drop_index(name, table_name="crm_saved_views")
        if ("table", "crm_saved_views") in objects:
            op.drop_table("crm_saved_views")

    if inspector.has_table("crm_property_definitions"):
        indexes = {item["name"] for item in inspector.get_indexes(
            "crm_property_definitions")}
        for name in ("ix_crm_property_definitions_tenant_status_sort",
                     "ix_crm_property_definitions_tenant"):
            if (("index", name) in objects and name in indexes):
                op.drop_index(name, table_name="crm_property_definitions")
        if ("table", "crm_property_definitions") in objects:
            op.drop_table("crm_property_definitions")

    if inspector.has_table("crm_contacts"):
        columns = {item["name"] for item in inspector.get_columns(
            "crm_contacts")}
        if (("column", "crm_contacts.custom_fields") in objects
                and "custom_fields" in columns):
            op.drop_column("crm_contacts", "custom_fields")

    bind.execute(owned.delete().where(owned.c.revision == revision))
    if not list(bind.execute(sa.select(owned.c.revision).limit(1))):
        op.drop_table(OWNERSHIP_TABLE)
