"""tracking event fingerprint and unique index

Revision ID: 0015
Revises: 0014
Create Date: 2026-08-05
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

from app.domain.models import tracking_event_fingerprint

revision: str = "0015"
down_revision: Union[str, None] = "0014"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

INDEX_NAME = "uq_tracking_events_event_fingerprint"


def upgrade() -> None:
    bind = op.get_bind()
    columns = {c["name"] for c in inspect(bind).get_columns("tracking_events")}
    if "event_fingerprint" not in columns:
        op.add_column(
            "tracking_events",
            sa.Column("event_fingerprint", sa.String(64), nullable=True))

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


def downgrade() -> None:
    bind = op.get_bind()
    indexes = {ix["name"] for ix in inspect(bind).get_indexes("tracking_events")}
    if INDEX_NAME in indexes:
        op.drop_index(INDEX_NAME, table_name="tracking_events")
    with op.batch_alter_table("tracking_events") as batch:
        batch.drop_column("event_fingerprint")
