"""Add recoverable CRM lifecycle state and immutable interaction corrections."""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from thor_platform.db import RLS_SQL


revision: str = "0168"
down_revision: Union[str, None] = "0167"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OWNERSHIP_TABLE = "_alembic_owned_objects_0168"


def _ensure_ownership(bind) -> None:
    if OWNERSHIP_TABLE not in sa.inspect(bind).get_table_names():
        op.create_table(OWNERSHIP_TABLE, sa.Column("revision", sa.String(16), nullable=False),
                       sa.Column("object_type", sa.String(16), nullable=False),
                       sa.Column("object_name", sa.String(128), nullable=False),
                       sa.PrimaryKeyConstraint("revision", "object_type", "object_name"))


def _record(bind, object_type: str, object_name: str) -> None:
    owned = sa.table(OWNERSHIP_TABLE, sa.column("revision", sa.String(16)),
                     sa.column("object_type", sa.String(16)),
                     sa.column("object_name", sa.String(128)))
    bind.execute(owned.insert().values(revision=revision, object_type=object_type, object_name=object_name))


def _has_table(bind, table: str) -> bool:
    return sa.inspect(bind).has_table(table)


def _add_column(bind, table: str, column: sa.Column) -> bool:
    if not _has_table(bind, table):
        return False
    names = {item["name"] for item in sa.inspect(bind).get_columns(table)}
    if column.name in names:
        return False
    op.add_column(table, column)
    _record(bind, "column", f"{table}.{column.name}")
    return True


def _add_index(bind, table: str, name: str, columns: list[str], *, unique=False) -> None:
    if not _has_table(bind, table):
        return
    indexes = {item["name"] for item in sa.inspect(bind).get_indexes(table)}
    if name not in indexes:
        op.create_index(name, table, columns, unique=unique)
        _record(bind, "index", name)


def upgrade() -> None:
    bind = op.get_bind()
    _ensure_ownership(bind)
    for table in ("crm_accounts", "crm_contacts", "crm_deals", "crm_tasks"):
        _add_column(bind, table, sa.Column("archived_at", sa.DateTime(), nullable=True))
        _add_index(bind, table, f"ix_{table}_archived_at", ["archived_at"])

    occurred_default = (sa.text("CURRENT_TIMESTAMP") if bind.dialect.name == "postgresql"
                        else sa.text("'1970-01-01 00:00:00'"))
    occurred_added = _add_column(bind, "crm_interactions", sa.Column(
        "occurred_at", sa.DateTime(), nullable=False, server_default=occurred_default))
    _add_column(bind, "crm_interactions", sa.Column("source", sa.String(32), nullable=False, server_default=""))
    _add_column(bind, "crm_interactions", sa.Column("external_id", sa.String(128), nullable=True))
    _add_column(bind, "crm_interactions", sa.Column("voided_at", sa.DateTime(), nullable=True))
    _add_column(bind, "crm_interactions", sa.Column("correction_of_id", sa.String(36), nullable=True))
    if _has_table(bind, "crm_interactions"):
        if occurred_added:
            # SQLite fills a newly added non-null column with its constant
            # default; replace that placeholder with the original event time.
            op.execute(sa.text("UPDATE crm_interactions SET occurred_at = created_at"))
        _add_index(bind, "crm_interactions", "ix_crm_interactions_occurred_at", ["occurred_at"])
        _add_index(bind, "crm_interactions", "ix_crm_interactions_voided_at", ["voided_at"])
        _add_index(bind, "crm_interactions", "ix_crm_interactions_correction_of_id", ["correction_of_id"])
        indexes = {item["name"] for item in sa.inspect(bind).get_indexes("crm_interactions")}
        uniques = {item["name"] for item in sa.inspect(bind).get_unique_constraints("crm_interactions")}
        if ("uq_crm_interactions_tenant_external_id" not in indexes
                and "uq_crm_interactions_tenant_external_id" not in uniques):
            # NULL external IDs remain repeatable; supplied IDs are tenant-scoped unique.
            op.create_index("uq_crm_interactions_tenant_external_id", "crm_interactions",
                            ["tenant_id", "external_id"], unique=True)
            _record(bind, "index", "uq_crm_interactions_tenant_external_id")
    if bind.dialect.name == "postgresql":
        op.execute(RLS_SQL)


def downgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind, OWNERSHIP_TABLE):
        return
    owned = sa.table(OWNERSHIP_TABLE, sa.column("revision", sa.String(16)),
                     sa.column("object_type", sa.String(16)),
                     sa.column("object_name", sa.String(128)))
    objects = set(bind.execute(sa.select(owned.c.object_type, owned.c.object_name).where(
        owned.c.revision == revision)).all())
    for table in ("crm_interactions", "crm_tasks", "crm_deals", "crm_contacts", "crm_accounts"):
        if not _has_table(bind, table):
            continue
        for name in [item["name"] for item in sa.inspect(bind).get_indexes(table)]:
            if ("index", name) in objects:
                op.drop_index(name, table_name=table)
        columns = {item["name"] for item in sa.inspect(bind).get_columns(table)}
        names = ("correction_of_id", "voided_at", "external_id", "source", "occurred_at") if table == "crm_interactions" else ("archived_at",)
        for column in names:
            if ("column", f"{table}.{column}") in objects and column in columns:
                op.drop_column(table, column)
    bind.execute(owned.delete().where(owned.c.revision == revision))
    if not list(bind.execute(sa.select(owned.c.revision).limit(1))):
        op.drop_table(OWNERSHIP_TABLE)
