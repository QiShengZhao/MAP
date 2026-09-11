"""tracking event fingerprint and unique index

Revision ID: 0015
Revises: 0014
Create Date: 2026-08-05
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

from MAPstore.backend.domain.commerce_order_models import tracking_event_fingerprint

revision: str = "0015"
down_revision: Union[str, None] = "0014"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

INDEX_NAME = "uq_tracking_events_event_fingerprint"
OWNERSHIP_TABLE = "_alembic_owned_objects_0015"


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
    columns = {c["name"] for c in inspect(bind).get_columns("tracking_events")}
    added_column = False
    if "event_fingerprint" not in columns:
        op.add_column(
            "tracking_events",
            sa.Column("event_fingerprint", sa.String(64), nullable=True))
        _record_owned(bind, "column", "tracking_events.event_fingerprint")
        added_column = True

    events = sa.table(
        "tracking_events",
        sa.column("id", sa.String(36)),
        sa.column("shipment_id", sa.String(36)),
        sa.column("occurred_at", sa.DateTime()),
        sa.column("location", sa.String(255)),
        sa.column("description", sa.Text()),
        sa.column("created_at", sa.DateTime()),
        sa.column("event_fingerprint", sa.String(64)),
    )
    rows = list(bind.execute(sa.select(events)).mappings())
    rows.sort(key=lambda row: (
        row["created_at"] is None,
        row["created_at"],
        row["id"],
    ))
    seen: set[tuple[str, str]] = set()
    for row in rows:
        fingerprint = tracking_event_fingerprint(
            row["occurred_at"], row["location"], row["description"])
        key = (row["shipment_id"], fingerprint)
        if key in seen:
            bind.execute(events.delete().where(events.c.id == row["id"]))
            continue
        seen.add(key)
        bind.execute(events.update().where(events.c.id == row["id"]).values(
            event_fingerprint=fingerprint))

    if added_column:
        with op.batch_alter_table("tracking_events") as batch:
            batch.alter_column(
                "event_fingerprint",
                existing_type=sa.String(64),
                nullable=False)

    indexes = {ix["name"] for ix in inspect(bind).get_indexes("tracking_events")}
    if INDEX_NAME not in indexes:
        op.create_index(
            INDEX_NAME, "tracking_events",
            ["shipment_id", "event_fingerprint"], unique=True)
        _record_owned(bind, "index", INDEX_NAME)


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
    owned = list(bind.execute(sa.select(
        ownership.c.object_type, ownership.c.object_name).where(
            ownership.c.revision == revision)).all())
    indexes = {ix["name"] for ix in inspect(bind).get_indexes("tracking_events")}
    columns = {col["name"] for col in inspect(bind).get_columns(
        "tracking_events")}
    for object_type, object_name in sorted(
            owned, key=lambda item: item[0] != "index"):
        if object_type == "index" and object_name in indexes:
            op.drop_index(object_name, table_name="tracking_events")
        elif (object_type == "column" and
              object_name == "tracking_events.event_fingerprint" and
              object_name.rsplit(".", 1)[-1] in columns):
            with op.batch_alter_table("tracking_events") as batch:
                batch.drop_column("event_fingerprint")
    bind.execute(ownership.delete().where(ownership.c.revision == revision))
    if not list(bind.execute(sa.select(ownership.c.revision).limit(1))):
        op.drop_table(OWNERSHIP_TABLE)
