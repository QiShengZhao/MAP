"""Persist native notification-provider receipts (P1 delivery hardening)."""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect


revision: str = "0161"
down_revision: Union[str, None] = "0160"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OWNERSHIP_TABLE = "_alembic_owned_objects_0161"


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
    if not inspect(bind).has_table("notification_messages"):
        return
    _ensure_ownership_table(bind)
    columns = {column["name"] for column in
               inspect(bind).get_columns("notification_messages")}
    if "provider_message_id" not in columns:
        with op.batch_alter_table("notification_messages") as batch:
            batch.add_column(sa.Column("provider_message_id", sa.String(255),
                                       nullable=False, server_default=""))
        _record_owned(bind, "column",
                      "notification_messages.provider_message_id")


def downgrade() -> None:
    bind = op.get_bind()
    if OWNERSHIP_TABLE not in inspect(bind).get_table_names():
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
    if inspect(bind).has_table("notification_messages"):
        columns = {column["name"] for column in
                   inspect(bind).get_columns("notification_messages")}
        if (("column", "notification_messages.provider_message_id") in owned
                and "provider_message_id" in columns):
            with op.batch_alter_table("notification_messages") as batch:
                batch.drop_column("provider_message_id")
    bind.execute(ownership.delete().where(ownership.c.revision == revision))
    if not list(bind.execute(sa.select(ownership.c.revision).limit(1))):
        op.drop_table(OWNERSHIP_TABLE)
