"""Persist immutable ERP receipts for provider-issued YunExpress waybills.

The receipt intentionally stores no raw carrier request or recipient address.
It keeps only a SHA-256 of the submitted request plus the minimum operational
references needed to prove that a specific ERP booking reached a provider.
Order-owned Shipment IDs stay on the ERP fulfillment saga as a remote DTO.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from thor_platform.db import RLS_SQL


revision: str = "0185"
down_revision: Union[str, None] = "0184"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SAGA_TABLE = "erp_fulfillment_sagas"
RECEIPT_TABLE = "erp_yunexpress_booking_receipts"
SAGA_SHIPMENT_COLUMN = "order_shipment_id"


def _has_table(name: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(name)


def _columns(name: str) -> set[str]:
    return {
        str(column["name"])
        for column in sa.inspect(op.get_bind()).get_columns(name)
    }


def _indexes(name: str) -> set[str]:
    return {
        str(index["name"])
        for index in sa.inspect(op.get_bind()).get_indexes(name)
        if index.get("name")
    }


def _create_receipt_table() -> None:
    op.create_table(
        RECEIPT_TABLE,
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("batch_id", sa.String(36), nullable=False),
        sa.Column("saga_id", sa.String(36), nullable=False),
        sa.Column("order_id", sa.String(64), nullable=False),
        sa.Column("provider", sa.String(32), nullable=False,
                  server_default="yunexpress"),
        sa.Column("service_code", sa.String(128), nullable=False,
                  server_default=""),
        sa.Column("customer_order_no", sa.String(64), nullable=False,
                  server_default=""),
        sa.Column("destination_country", sa.String(2), nullable=False,
                  server_default=""),
        sa.Column("tracking_no", sa.String(128), nullable=False,
                  server_default=""),
        sa.Column("payload_sha256", sa.String(64), nullable=False,
                  server_default=""),
        sa.Column("provider_accepted_at", sa.DateTime(), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("status", sa.String(24), nullable=False,
                  server_default="accepted"),
        sa.Column("created_at", sa.DateTime(), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.UniqueConstraint("tenant_id", "saga_id",
                            name="uq_erp_yunexpress_receipt_saga"),
        sa.UniqueConstraint("tenant_id", "batch_id", "order_id",
                            name="uq_erp_yunexpress_receipt_batch_order"),
        sa.UniqueConstraint("tenant_id", "tracking_no",
                            name="uq_erp_yunexpress_receipt_tracking"),
        sa.CheckConstraint("provider = 'yunexpress'",
                           name="ck_erp_yunexpress_receipt_provider"),
        sa.CheckConstraint("length(trim(service_code)) > 0",
                           name="ck_erp_yunexpress_receipt_service"),
        sa.CheckConstraint("length(trim(customer_order_no)) > 0",
                           name="ck_erp_yunexpress_receipt_customer_order"),
        sa.CheckConstraint("length(destination_country) = 2 AND "
                           "destination_country = upper(destination_country)",
                           name="ck_erp_yunexpress_receipt_country"),
        sa.CheckConstraint("length(trim(tracking_no)) > 0",
                           name="ck_erp_yunexpress_receipt_tracking"),
        sa.CheckConstraint("length(payload_sha256) = 64",
                           name="ck_erp_yunexpress_receipt_payload_hash"),
    )


def _ensure_receipt_indexes() -> None:
    existing = _indexes(RECEIPT_TABLE)
    for name, columns in (
        ("ix_erp_yunexpress_booking_receipts_tenant_id", ["tenant_id"]),
        ("ix_erp_yunexpress_booking_receipts_batch_id", ["batch_id"]),
        ("ix_erp_yunexpress_booking_receipts_saga_id", ["saga_id"]),
        ("ix_erp_yunexpress_booking_receipts_order_id", ["order_id"]),
        ("ix_erp_yunexpress_booking_receipts_status", ["status"]),
        ("ix_erp_yunexpress_receipt_batch",
         ["tenant_id", "batch_id", "created_at"]),
        ("ix_erp_yunexpress_receipt_order", ["tenant_id", "order_id"]),
    ):
        if name not in existing:
            op.create_index(name, RECEIPT_TABLE, columns)


def upgrade() -> None:
    # ``0001`` creates current metadata for fresh databases.  Existing ERP
    # deployments need both the receipt table and the new Order-shipment DTO
    # column; every step is deliberately idempotent for an interrupted rollout.
    if not _has_table(RECEIPT_TABLE):
        _create_receipt_table()
    _ensure_receipt_indexes()

    if (_has_table(SAGA_TABLE)
            and SAGA_SHIPMENT_COLUMN not in _columns(SAGA_TABLE)):
        op.add_column(
            SAGA_TABLE,
            sa.Column(SAGA_SHIPMENT_COLUMN, sa.String(36), nullable=False,
                      server_default=""),
        )

    if op.get_bind().dialect.name == "postgresql":
        # The generic policy installer includes this tenant-scoped ERP table
        # while preserving the service-context access used by saga workers.
        op.execute(RLS_SQL)


def downgrade() -> None:
    if _has_table(RECEIPT_TABLE):
        op.drop_table(RECEIPT_TABLE)
    if (_has_table(SAGA_TABLE)
            and SAGA_SHIPMENT_COLUMN in _columns(SAGA_TABLE)):
        # Batch mode keeps the rollback valid for the SQLite migration tests.
        with op.batch_alter_table(SAGA_TABLE) as batch:
            batch.drop_column(SAGA_SHIPMENT_COLUMN)
