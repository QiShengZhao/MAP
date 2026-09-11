"""Add immutable marketing template revisions and campaign revision pins."""
from typing import Sequence, Union
from uuid import uuid4

import sqlalchemy as sa
from alembic import op

from thor_platform.db import RLS_SQL


revision: str = "0169"
down_revision: Union[str, None] = "0168"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OWNERSHIP_TABLE = "_alembic_owned_objects_0169"


def _ensure_ownership(bind) -> None:
    if OWNERSHIP_TABLE not in sa.inspect(bind).get_table_names():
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


def _has_table(bind, name: str) -> bool:
    return sa.inspect(bind).has_table(name)


def _add_column(bind, table: str, column: sa.Column) -> None:
    if not _has_table(bind, table):
        return
    columns = {item["name"] for item in sa.inspect(bind).get_columns(table)}
    if column.name not in columns:
        op.add_column(table, column)
        _record(bind, "column", f"{table}.{column.name}")


def _add_index(bind, table: str, name: str, columns: list[str], *, unique=False):
    if not _has_table(bind, table):
        return
    indexes = {item["name"] for item in sa.inspect(bind).get_indexes(table)}
    if name not in indexes:
        op.create_index(name, table, columns, unique=unique)
        _record(bind, "index", name)


def upgrade() -> None:
    bind = op.get_bind()
    _ensure_ownership(bind)
    if not _has_table(bind, "erp_marketing_template_revisions"):
        op.create_table(
            "erp_marketing_template_revisions",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("template_id", sa.String(36), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False),
            sa.Column("channel", sa.String(24), nullable=False,
                      server_default="email"),
            sa.Column("subject", sa.String(255), nullable=False,
                      server_default=""),
            sa.Column("content", sa.Text(), nullable=False,
                      server_default=""),
            sa.Column("source", sa.String(32), nullable=False,
                      server_default=""),
            sa.Column("created_by", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint(
                "tenant_id", "template_id", "version",
                name="uq_erp_mkt_template_revision_version"),
        )
        _record(bind, "table", "erp_marketing_template_revisions")

    _add_column(bind, "erp_marketing_templates", sa.Column(
        "current_revision", sa.Integer(), nullable=False, server_default="1"))
    _add_column(bind, "erp_marketing_campaigns", sa.Column(
        "template_revision_id", sa.String(36), nullable=False,
        server_default=""))
    _add_index(bind, "erp_marketing_template_revisions",
               "ix_erp_mkt_template_revisions_tenant_template_version",
               ["tenant_id", "template_id", "version"])
    _add_index(bind, "erp_marketing_template_revisions",
               "ix_erp_mkt_template_revisions_template_id", ["template_id"])
    _add_index(bind, "erp_marketing_templates",
               "ix_erp_marketing_templates_current_revision",
               ["tenant_id", "current_revision"])
    _add_index(bind, "erp_marketing_campaigns",
               "ix_erp_marketing_campaigns_template_revision_id",
               ["tenant_id", "template_revision_id"])

    if _has_table(bind, "erp_marketing_templates") and _has_table(
            bind, "erp_marketing_template_revisions"):
        templates = sa.table(
            "erp_marketing_templates",
            sa.column("id", sa.String(36)),
            sa.column("tenant_id", sa.String(36)),
            sa.column("name", sa.String(160)),
            sa.column("channel", sa.String(24)),
            sa.column("subject", sa.String(255)),
            sa.column("content", sa.Text()),
            sa.column("current_revision", sa.Integer()),
        )
        revisions = sa.table(
            "erp_marketing_template_revisions",
            sa.column("id", sa.String(36)),
            sa.column("tenant_id", sa.String(36)),
            sa.column("template_id", sa.String(36)),
            sa.column("version", sa.Integer()),
            sa.column("channel", sa.String(24)),
            sa.column("subject", sa.String(255)),
            sa.column("content", sa.Text()),
            sa.column("source", sa.String(32)),
            sa.column("created_by", sa.String(36)),
            sa.column("created_at", sa.DateTime()),
        )
        template_rows = bind.execute(sa.select(templates)).mappings().all()
        for template in template_rows:
            version = int(template["current_revision"] or 1)
            existing = bind.execute(sa.select(revisions.c.id).where(
                revisions.c.tenant_id == template["tenant_id"],
                revisions.c.template_id == template["id"],
                revisions.c.version == version)).first()
            if existing:
                continue
            bind.execute(revisions.insert().values(
                id=str(uuid4()), tenant_id=template["tenant_id"],
                template_id=template["id"], version=version,
                channel=template["channel"] or "email",
                subject=template["subject"] or "",
                content=template["content"] or "", source="migration_0169",
                created_by="", created_at=sa.func.current_timestamp()))

        if _has_table(bind, "erp_marketing_campaigns"):
            campaigns = sa.table(
                "erp_marketing_campaigns",
                sa.column("id", sa.String(36)),
                sa.column("tenant_id", sa.String(36)),
                sa.column("template_id", sa.String(36)),
                sa.column("template_revision_id", sa.String(36)),
            )
            revision_map = {
                (row["tenant_id"], row["template_id"], row["version"]): row["id"]
                for row in bind.execute(sa.select(
                    revisions.c.id, revisions.c.tenant_id,
                    revisions.c.template_id, revisions.c.version)).mappings()
            }
            current_versions = {
                (row["tenant_id"], row["id"]): int(
                    row["current_revision"] or 1)
                for row in template_rows
            }
            for campaign in bind.execute(sa.select(campaigns)).mappings():
                template_id = campaign["template_id"] or ""
                if not template_id:
                    continue
                version = current_versions.get(
                    (campaign["tenant_id"], template_id), 1)
                revision_id = revision_map.get(
                    (campaign["tenant_id"], template_id, version))
                if revision_id and not campaign["template_revision_id"]:
                    bind.execute(campaigns.update().where(
                        campaigns.c.id == campaign["id"],
                        campaigns.c.tenant_id == campaign["tenant_id"]).values(
                            template_revision_id=revision_id))

    if bind.dialect.name == "postgresql":
        op.execute(RLS_SQL)


def downgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind, OWNERSHIP_TABLE):
        return
    owned_table = sa.table(
        OWNERSHIP_TABLE,
        sa.column("revision", sa.String(16)),
        sa.column("object_type", sa.String(16)),
        sa.column("object_name", sa.String(128)),
    )
    owned = set(bind.execute(sa.select(
        owned_table.c.object_type, owned_table.c.object_name).where(
            owned_table.c.revision == revision)).all())
    for table in ("erp_marketing_campaigns", "erp_marketing_templates",
                  "erp_marketing_template_revisions"):
        if not _has_table(bind, table):
            continue
        for index in sa.inspect(bind).get_indexes(table):
            if ("index", index["name"]) in owned:
                op.drop_index(index["name"], table_name=table)
        columns = {item["name"] for item in sa.inspect(bind).get_columns(table)}
        for column in ("template_revision_id",) if table == "erp_marketing_campaigns" else ("current_revision",) if table == "erp_marketing_templates" else ():
            if ("column", f"{table}.{column}") in owned and column in columns:
                op.drop_column(table, column)
        if ("table", table) in owned:
            op.drop_table(table)
    bind.execute(owned_table.delete().where(owned_table.c.revision == revision))
    if not list(bind.execute(sa.select(owned_table.c.revision).limit(1))):
        op.drop_table(OWNERSHIP_TABLE)
