"""Durable idempotency and replay response for buyer checkout creation."""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0153"
down_revision: Union[str, None] = "0152"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _columns() -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns("orders")}


def upgrade() -> None:
    if not sa.inspect(op.get_bind()).has_table("orders"):
        return
    columns = _columns()
    with op.batch_alter_table("orders") as batch:
        if "checkout_idempotency_key" not in columns:
            batch.add_column(sa.Column("checkout_idempotency_key", sa.String(128),
                                       nullable=True))
        if "checkout_request_hash" not in columns:
            batch.add_column(sa.Column("checkout_request_hash", sa.String(64),
                                       nullable=False, server_default=""))
        if "checkout_url" not in columns:
            batch.add_column(sa.Column("checkout_url", sa.String(2048),
                                       nullable=False, server_default=""))
        if "checkout_expires_at" not in columns:
            batch.add_column(sa.Column("checkout_expires_at", sa.String(64),
                                       nullable=False, server_default=""))
    indexes = {index["name"] for index in sa.inspect(op.get_bind()).get_indexes("orders")}
    if "uq_orders_checkout_idempotency_key" not in indexes:
        op.create_index("uq_orders_checkout_idempotency_key", "orders",
                        ["checkout_idempotency_key"], unique=True)


def downgrade() -> None:
    if not sa.inspect(op.get_bind()).has_table("orders"):
        return
    indexes = {index["name"] for index in sa.inspect(op.get_bind()).get_indexes("orders")}
    if "uq_orders_checkout_idempotency_key" in indexes:
        op.drop_index("uq_orders_checkout_idempotency_key", table_name="orders")
    columns = _columns()
    with op.batch_alter_table("orders") as batch:
        for name in ("checkout_expires_at", "checkout_url", "checkout_request_hash",
                     "checkout_idempotency_key"):
            if name in columns:
                batch.drop_column(name)
