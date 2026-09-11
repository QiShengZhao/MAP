"""Add durable ERP fulfillment routing rules and batch assignments."""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from thor_platform.db import RLS_SQL


revision: str = "0176"
down_revision: Union[str, None] = "0175"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OWNERSHIP_TABLE = "_alembic_owned_objects_0176"
RULES = "erp_fulfillment_rules"
ITEMS = "erp_fulfillment_items"


def _owned(bind):
    table = sa.table(
        OWNERSHIP_TABLE,
        sa.column("revision", sa.String(16)),
        sa.column("object_type", sa.String(16)),
        sa.column("object_name", sa.String(128)),
    )
    return table


def _record(bind, object_type: str, object_name: str) -> None:
    bind.execute(_owned(bind).insert().values(
        revision=revision, object_type=object_type, object_name=object_name))


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table(OWNERSHIP_TABLE):
        op.create_table(
            OWNERSHIP_TABLE,
            sa.Column("revision", sa.String(16), nullable=False),
            sa.Column("object_type", sa.String(16), nullable=False),
            sa.Column("object_name", sa.String(128), nullable=False),
            sa.PrimaryKeyConstraint("revision", "object_type", "object_name"),
        )
    if not inspector.has_table(RULES):
        op.create_table(
            RULES,
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("priority", sa.Integer(), nullable=False,
                      server_default="100"),
            sa.Column("enabled", sa.Boolean(), nullable=False,
                      server_default=sa.true()),
            sa.Column("conditions_json", sa.JSON(), nullable=False,
                      server_default=sa.text("'{}'")),
            sa.Column("carrier_id", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("warehouse_id", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.Column("updated_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.UniqueConstraint(
                "tenant_id", "name",
                name="uq_erp_fulfillment_rules_tenant_name"),
        )
        op.create_index(
            "ix_erp_fulfillment_rules_tenant_id", RULES, ["tenant_id"])
        op.create_index(
            "ix_erp_fulfillment_rules_tenant_priority", RULES,
            ["tenant_id", "enabled", "priority", "created_at"])
        _record(bind, "table", RULES)

    inspector = sa.inspect(bind)
    if inspector.has_table(ITEMS):
        columns = {row["name"] for row in inspector.get_columns(ITEMS)}
        additions = []
        if "routing_rule_id" not in columns:
            additions.append(sa.Column(
                "routing_rule_id", sa.String(36), nullable=False,
                server_default=""))
        if "warehouse_id" not in columns:
            additions.append(sa.Column(
                "warehouse_id", sa.String(36), nullable=False,
                server_default=""))
        if additions:
            with op.batch_alter_table(ITEMS) as batch:
                for column in additions:
                    batch.add_column(column)
            for column in additions:
                _record(bind, "column", f"{ITEMS}.{column.name}")
        inspector = sa.inspect(bind)
        indexes = {row["name"] for row in inspector.get_indexes(ITEMS)}
        for name, columns in (
            ("ix_erp_fulfillment_items_routing_rule_id", ["routing_rule_id"]),
            ("ix_erp_fulfillment_items_warehouse_id", ["warehouse_id"]),
        ):
            if name not in indexes:
                op.create_index(name, ITEMS, columns)
                _record(bind, "index", name)

    if bind.dialect.name == "postgresql":
        op.execute(RLS_SQL)


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table(OWNERSHIP_TABLE):
        return
    owned_table = _owned(bind)
    owned = set(bind.execute(sa.select(
        owned_table.c.object_type, owned_table.c.object_name).where(
            owned_table.c.revision == revision)).all())
    if inspector.has_table(ITEMS):
        indexes = {row["name"] for row in inspector.get_indexes(ITEMS)}
        for name in ("ix_erp_fulfillment_items_routing_rule_id",
                     "ix_erp_fulfillment_items_warehouse_id"):
            if ("index", name) in owned and name in indexes:
                op.drop_index(name, table_name=ITEMS)
        columns = {row["name"] for row in sa.inspect(bind).get_columns(ITEMS)}
        with op.batch_alter_table(ITEMS) as batch:
            for name in ("warehouse_id", "routing_rule_id"):
                if (("column", f"{ITEMS}.{name}") in owned
                        and name in columns):
                    batch.drop_column(name)
    if (("table", RULES) in owned
            and sa.inspect(bind).has_table(RULES)):
        op.drop_table(RULES)
    bind.execute(owned_table.delete().where(
        owned_table.c.revision == revision))
    if not list(bind.execute(sa.select(owned_table.c.revision).limit(1))):
        op.drop_table(OWNERSHIP_TABLE)
