"""Persist the B2B quote/order handoff receipt and immutable snapshots."""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from thor_platform.db import RLS_SQL


revision: str = "0165"
down_revision: Union[str, None] = "0164"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(name: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(name)


def _columns(name: str) -> set[str]:
    return {item["name"] for item in sa.inspect(op.get_bind()).get_columns(name)}


def upgrade() -> None:
    bind = op.get_bind()

    if _has_table("b2b_quote_requests"):
        columns = _columns("b2b_quote_requests")
        with op.batch_alter_table("b2b_quote_requests") as batch:
            if "handoff_idempotency_key" not in columns:
                batch.add_column(sa.Column("handoff_idempotency_key",
                                           sa.String(128), nullable=False,
                                           server_default=""))
            if "handoff_request_hash" not in columns:
                batch.add_column(sa.Column("handoff_request_hash",
                                           sa.String(64), nullable=False,
                                           server_default=""))
            if "order_id" not in columns:
                batch.add_column(sa.Column("order_id", sa.String(36),
                                           nullable=False, server_default=""))
        indexes = {item["name"] for item in sa.inspect(bind).get_indexes(
            "b2b_quote_requests")}
        if "ix_b2b_quote_requests_handoff_idempotency_key" not in indexes:
            op.create_index("ix_b2b_quote_requests_handoff_idempotency_key",
                            "b2b_quote_requests", ["handoff_idempotency_key"])
        if "ix_b2b_quote_requests_order_id" not in indexes:
            op.create_index("ix_b2b_quote_requests_order_id",
                            "b2b_quote_requests", ["order_id"])

    if _has_table("orders"):
        columns = _columns("orders")
        with op.batch_alter_table("orders") as batch:
            if "b2b_quote_id" not in columns:
                batch.add_column(sa.Column("b2b_quote_id", sa.String(36),
                                           nullable=True))
            if "b2b_contact_id" not in columns:
                batch.add_column(sa.Column("b2b_contact_id", sa.String(36),
                                           nullable=False, server_default=""))
            if "b2b_quote_snapshot" not in columns:
                batch.add_column(sa.Column("b2b_quote_snapshot", sa.JSON(),
                                           nullable=False,
                                           server_default=sa.text("'{}'")))
            if "b2b_contact_snapshot" not in columns:
                batch.add_column(sa.Column("b2b_contact_snapshot", sa.JSON(),
                                           nullable=False,
                                           server_default=sa.text("'{}'")))
            if "b2b_handoff_request_hash" not in columns:
                batch.add_column(sa.Column("b2b_handoff_request_hash",
                                           sa.String(64), nullable=False,
                                           server_default=""))
        indexes = {item["name"] for item in sa.inspect(bind).get_indexes(
            "orders")}
        if "ix_orders_b2b_quote_id" not in indexes:
            op.create_index("ix_orders_b2b_quote_id", "orders", ["b2b_quote_id"])
        if "ix_orders_b2b_contact_id" not in indexes:
            op.create_index("ix_orders_b2b_contact_id", "orders",
                            ["b2b_contact_id"])
        if "uq_orders_b2b_quote" not in indexes:
            # NULL is used for non-B2B orders, so this remains a one-order-per
            # quote constraint without colliding with existing storefront rows.
            op.create_index("uq_orders_b2b_quote", "orders",
                            ["seller_tenant_id", "b2b_quote_id"], unique=True)

    if not _has_table("b2b_order_handoffs"):
        op.create_table(
            "b2b_order_handoffs",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("idempotency_key", sa.String(128), nullable=False),
            sa.Column("request_hash", sa.String(64), nullable=False,
                      server_default=""),
            sa.Column("quote_id", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("contact_id", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("order_id", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("attempt", sa.Integer(), nullable=False,
                      server_default="1"),
            sa.Column("status", sa.String(24), nullable=False,
                      server_default="reserving"),
            sa.Column("stock_lines", sa.JSON(), nullable=False,
                      server_default=sa.text("'[]'")),
            sa.Column("last_error", sa.Text(), nullable=False,
                      server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("tenant_id", "idempotency_key",
                                name="uq_b2b_order_handoffs_tenant_key"),
        )
    indexes = {item["name"] for item in sa.inspect(bind).get_indexes(
        "b2b_order_handoffs")}
    if "ix_b2b_order_handoffs_tenant_id" not in indexes:
        op.create_index("ix_b2b_order_handoffs_tenant_id",
                        "b2b_order_handoffs", ["tenant_id"])
    if "ix_b2b_order_handoffs_quote_id" not in indexes:
        op.create_index("ix_b2b_order_handoffs_quote_id",
                        "b2b_order_handoffs", ["quote_id"])
    if "ix_b2b_order_handoffs_order_id" not in indexes:
        op.create_index("ix_b2b_order_handoffs_order_id",
                        "b2b_order_handoffs", ["order_id"])
    if "ix_b2b_order_handoffs_status" not in indexes:
        op.create_index("ix_b2b_order_handoffs_status",
                        "b2b_order_handoffs", ["status", "updated_at"])
    if bind.dialect.name == "postgresql":
        op.execute(RLS_SQL)


def downgrade() -> None:
    bind = op.get_bind()
    if _has_table("b2b_order_handoffs"):
        op.drop_table("b2b_order_handoffs")
    if _has_table("orders"):
        indexes = {item["name"] for item in sa.inspect(bind).get_indexes(
            "orders")}
        for name in ("uq_orders_b2b_quote", "ix_orders_b2b_contact_id",
                     "ix_orders_b2b_quote_id"):
            if name in indexes:
                op.drop_index(name, table_name="orders")
        columns = _columns("orders")
        with op.batch_alter_table("orders") as batch:
            for name in ("b2b_handoff_request_hash", "b2b_contact_snapshot",
                         "b2b_quote_snapshot", "b2b_contact_id",
                         "b2b_quote_id"):
                if name in columns:
                    batch.drop_column(name)
    if _has_table("b2b_quote_requests"):
        indexes = {item["name"] for item in sa.inspect(bind).get_indexes(
            "b2b_quote_requests")}
        for name in ("ix_b2b_quote_requests_order_id",
                     "ix_b2b_quote_requests_handoff_idempotency_key"):
            if name in indexes:
                op.drop_index(name, table_name="b2b_quote_requests")
        columns = _columns("b2b_quote_requests")
        with op.batch_alter_table("b2b_quote_requests") as batch:
            for name in ("order_id", "handoff_request_hash",
                         "handoff_idempotency_key"):
                if name in columns:
                    batch.drop_column(name)
