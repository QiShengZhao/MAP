"""Upgrade ORDER webhook idempotency rows into durable payment receipts.

``processed_webhook_events`` already owns Shop payment event uniqueness.  This
revision adds the secret-free evidence needed to prove a verified Stripe
delivery, its replay count, correlation references, and handler outcome.
Existing pre-receipt rows remain truthfully marked ``claimed`` with no digest
or verification timestamp; the migration must not invent provider evidence.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0184"
down_revision: Union[str, None] = "0183"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "processed_webhook_events"

_COLUMNS = (
    ("payload_sha256", sa.Column("payload_sha256", sa.String(64),
                                  nullable=False, server_default="")),
    ("verified_at", sa.Column("verified_at", sa.DateTime(), nullable=True)),
    ("order_id", sa.Column("order_id", sa.String(36), nullable=False,
                            server_default="")),
    ("order_no", sa.Column("order_no", sa.String(64), nullable=False,
                            server_default="")),
    ("checkout_session_id", sa.Column("checkout_session_id", sa.String(128),
                                       nullable=False, server_default="")),
    ("payment_ref", sa.Column("payment_ref", sa.String(128), nullable=False,
                               server_default="")),
    ("refund_ref", sa.Column("refund_ref", sa.String(128), nullable=False,
                              server_default="")),
    ("processing_outcome", sa.Column("processing_outcome", sa.String(32),
                                     nullable=False, server_default="claimed")),
    ("delivery_count", sa.Column("delivery_count", sa.Integer(),
                                  nullable=False, server_default="1")),
    ("duplicate_count", sa.Column("duplicate_count", sa.Integer(),
                                   nullable=False, server_default="0")),
    ("payload_mismatch_count", sa.Column("payload_mismatch_count", sa.Integer(),
                                          nullable=False, server_default="0")),
    ("processing_started_at", sa.Column("processing_started_at", sa.DateTime(),
                                         nullable=True)),
    ("processed_at", sa.Column("processed_at", sa.DateTime(), nullable=True)),
    ("last_seen_at", sa.Column("last_seen_at", sa.DateTime(), nullable=True)),
    ("last_error", sa.Column("last_error", sa.String(128), nullable=False,
                              server_default="")),
)

_INDEXES = (
    ("ix_processed_webhook_events_order_id", ("order_id",)),
    ("ix_processed_webhook_events_payment_ref", ("payment_ref",)),
    ("ix_processed_webhook_events_verified_at", ("verified_at",)),
)


def _has_table() -> bool:
    return sa.inspect(op.get_bind()).has_table(TABLE)


def _columns() -> set[str]:
    return {str(column["name"])
            for column in sa.inspect(op.get_bind()).get_columns(TABLE)}


def _indexes() -> set[str]:
    return {str(index["name"])
            for index in sa.inspect(op.get_bind()).get_indexes(TABLE)
            if index.get("name")}


def upgrade() -> None:
    # Fresh databases create current ORM metadata in the initial revision;
    # production databases need only the missing columns/indexes.
    if not _has_table():
        return
    existing = _columns()
    for name, column in _COLUMNS:
        if name not in existing:
            op.add_column(TABLE, column)

    existing_indexes = _indexes()
    for name, columns in _INDEXES:
        if name not in existing_indexes:
            op.create_index(name, TABLE, list(columns))


def downgrade() -> None:
    if not _has_table():
        return
    indexes = _indexes()
    for name, _columns_for_index in reversed(_INDEXES):
        if name in indexes:
            op.drop_index(name, table_name=TABLE)

    existing = _columns()
    # Batch mode keeps the rollback valid for the SQLite test/database path.
    with op.batch_alter_table(TABLE) as batch:
        for name, _column in reversed(_COLUMNS):
            if name in existing:
                batch.drop_column(name)
