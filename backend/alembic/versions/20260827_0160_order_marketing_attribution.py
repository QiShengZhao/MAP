"""Persist the storefront attribution session on checkout orders."""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0160"
down_revision: Union[str, None] = "0159"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OWNERSHIP_TABLE = "_alembic_owned_objects_0160"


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
    inspector = sa.inspect(bind)
    if not inspector.has_table("orders"):
        return
    _ensure_ownership_table(bind)
    columns = {column["name"] for column in inspector.get_columns("orders")}
    if "marketing_session_id" not in columns:
        op.add_column(
            "orders",
            sa.Column("marketing_session_id", sa.String(64), nullable=False,
                      server_default=""),
        )
        _record_owned(bind, "column", "orders.marketing_session_id")
    indexes = {index["name"] for index in inspector.get_indexes("orders")}
    if "ix_orders_marketing_session_id" not in indexes:
        op.create_index("ix_orders_marketing_session_id", "orders",
                        ["marketing_session_id"])
        _record_owned(bind, "index", "ix_orders_marketing_session_id")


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
    if inspector.has_table("orders"):
        indexes = {index["name"] for index in inspector.get_indexes("orders")}
        if (("index", "ix_orders_marketing_session_id") in owned
                and "ix_orders_marketing_session_id" in indexes):
            op.drop_index("ix_orders_marketing_session_id", table_name="orders")
        columns = {column["name"] for column in inspector.get_columns("orders")}
        if (("column", "orders.marketing_session_id") in owned
                and "marketing_session_id" in columns):
            op.drop_column("orders", "marketing_session_id")
    bind.execute(ownership.delete().where(ownership.c.revision == revision))
    if not list(bind.execute(sa.select(ownership.c.revision).limit(1))):
        op.drop_table(OWNERSHIP_TABLE)
