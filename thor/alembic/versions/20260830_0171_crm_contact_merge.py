"""Add tenant-scoped CRM contact merge lineage."""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from thor_platform.db import RLS_SQL


revision: str = "0171"
down_revision: Union[str, None] = "0170"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OWNERSHIP_TABLE = "_alembic_owned_objects_0171"


def _has_table(bind, table: str) -> bool:
    return sa.inspect(bind).has_table(table)


def _ensure_ownership(bind) -> None:
    if not _has_table(bind, OWNERSHIP_TABLE):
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
    _add_column(bind, "crm_contacts", sa.Column(
        "merged_into_id", sa.String(36), nullable=True))
    _add_column(bind, "crm_contacts", sa.Column(
        "merged_at", sa.DateTime(), nullable=True))
    _add_index(bind, "crm_contacts", "ix_crm_contacts_tenant_merged_into",
               ["tenant_id", "merged_into_id"])
    if bind.dialect.name == "postgresql":
        op.execute(RLS_SQL)


def downgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind, OWNERSHIP_TABLE):
        # No ownership ledger means this installation may predate this
        # migration; retain all data and schema rather than guessing.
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
    if not objects:
        return

    if _has_table(bind, "crm_contacts"):
        indexes = {item["name"] for item in sa.inspect(bind).get_indexes(
            "crm_contacts")}
        if ("index", "ix_crm_contacts_tenant_merged_into") in objects and \
                "ix_crm_contacts_tenant_merged_into" in indexes:
            op.drop_index("ix_crm_contacts_tenant_merged_into",
                          table_name="crm_contacts")
        columns = {item["name"] for item in sa.inspect(bind).get_columns(
            "crm_contacts")}
        for name in ("merged_at", "merged_into_id"):
            if ("column", f"crm_contacts.{name}") in objects and name in columns:
                op.drop_column("crm_contacts", name)

    bind.execute(owned.delete().where(owned.c.revision == revision))
    if not list(bind.execute(sa.select(owned.c.revision).limit(1))):
        op.drop_table(OWNERSHIP_TABLE)
