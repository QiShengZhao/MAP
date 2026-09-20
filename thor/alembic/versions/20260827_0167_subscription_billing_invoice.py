"""Add durable subscription-billing receipts and invoice order handoffs."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from thor_platform.db import RLS_SQL


revision: str = "0167"
down_revision: Union[str, None] = "0166"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OWNERSHIP_TABLE = "_alembic_owned_objects_0167"


def _has_table(name: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(name)


def _columns(name: str) -> set[str]:
    return {item["name"] for item in sa.inspect(op.get_bind()).get_columns(name)}


def _ensure_ownership(bind) -> None:
    if OWNERSHIP_TABLE not in sa.inspect(bind).get_table_names():
        op.create_table(
            OWNERSHIP_TABLE,
            sa.Column("revision", sa.String(16), nullable=False),
            sa.Column("object_type", sa.String(16), nullable=False),
            sa.Column("object_name", sa.String(128), nullable=False),
            sa.PrimaryKeyConstraint("revision", "object_type", "object_name"),
        )


def _record_owned(bind, object_type: str, object_name: str) -> None:
    owned = sa.table(
        OWNERSHIP_TABLE,
        sa.column("revision", sa.String(16)),
        sa.column("object_type", sa.String(16)),
        sa.column("object_name", sa.String(128)),
    )
    bind.execute(owned.insert().values(
        revision=revision, object_type=object_type, object_name=object_name))


def _add_index(bind, table: str, name: str, columns: list[str], *, unique=False) -> None:
    if not _has_table(table):
        return
    inspector = sa.inspect(bind)
    indexes = {item["name"] for item in inspector.get_indexes(table)}
    constraints = {item["name"] for item in inspector.get_unique_constraints(table)}
    if name not in indexes and name not in constraints:
        op.create_index(name, table, columns, unique=unique)
        _record_owned(bind, "index", name)


def upgrade() -> None:
    bind = op.get_bind()
    _ensure_ownership(bind)

    if _has_table("orders"):
        columns = _columns("orders")
        missing_columns = []
        if "subscription_id" not in columns:
            missing_columns.append(sa.Column("subscription_id", sa.String(36),
                                             nullable=True))
        if "subscription_billing_period" not in columns:
            missing_columns.append(sa.Column("subscription_billing_period",
                                             sa.String(64), nullable=True))
        if "subscription_invoice_request_hash" not in columns:
            missing_columns.append(sa.Column("subscription_invoice_request_hash",
                                             sa.String(64), nullable=False,
                                             server_default=""))
        with op.batch_alter_table("orders") as batch:
            for column in missing_columns:
                batch.add_column(column)
        for column in missing_columns:
            _record_owned(bind, "column", f"orders.{column.name}")
        _add_index(bind, "orders", "ix_orders_subscription_id",
                   ["subscription_id"])
        _add_index(bind, "orders", "ix_orders_subscription_billing_period",
                   ["subscription_billing_period"])
        _add_index(bind, "orders", "uq_orders_subscription_period",
                   ["seller_tenant_id", "subscription_id",
                    "subscription_billing_period"], unique=True)

    if not _has_table("subscription_billing_receipts"):
        op.create_table(
            "subscription_billing_receipts",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("subscription_id", sa.String(36), nullable=False),
            sa.Column("billing_period_key", sa.String(64), nullable=False),
            sa.Column("idempotency_key", sa.String(128), nullable=False),
            sa.Column("request_hash", sa.String(64), nullable=False,
                      server_default=""),
            sa.Column("order_id", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("attempt", sa.Integer(), nullable=False,
                      server_default="1"),
            sa.Column("status", sa.String(24), nullable=False,
                      server_default="started"),
            sa.Column("payload", sa.JSON(), nullable=False,
                      server_default=sa.text("'{}'")),
            sa.Column("last_error", sa.Text(), nullable=False,
                      server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint(
                "tenant_id", "subscription_id", "billing_period_key",
                name="uq_subscription_billing_period"),
            sa.UniqueConstraint(
                "tenant_id", "idempotency_key",
                name="uq_subscription_billing_tenant_key"),
        )
        _record_owned(bind, "table", "subscription_billing_receipts")
    _add_index(bind, "subscription_billing_receipts",
               "ix_subscription_billing_receipts_tenant_id", ["tenant_id"])
    _add_index(bind, "subscription_billing_receipts",
               "ix_subscription_billing_receipts_subscription_id",
               ["subscription_id"])
    _add_index(bind, "subscription_billing_receipts",
               "ix_subscription_billing_receipts_order_id", ["order_id"])
    _add_index(bind, "subscription_billing_receipts",
               "ix_subscription_billing_status_updated", ["status", "updated_at"])

    if not _has_table("subscription_order_handoffs"):
        op.create_table(
            "subscription_order_handoffs",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("subscription_id", sa.String(36), nullable=False),
            sa.Column("billing_period_key", sa.String(64), nullable=False),
            sa.Column("idempotency_key", sa.String(128), nullable=False),
            sa.Column("request_hash", sa.String(64), nullable=False,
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
            sa.UniqueConstraint(
                "tenant_id", "idempotency_key",
                name="uq_subscription_order_handoffs_tenant_key"),
            sa.UniqueConstraint(
                "tenant_id", "subscription_id", "billing_period_key",
                name="uq_subscription_order_handoffs_period"),
        )
        _record_owned(bind, "table", "subscription_order_handoffs")
    _add_index(bind, "subscription_order_handoffs",
               "ix_subscription_order_handoffs_tenant_id", ["tenant_id"])
    _add_index(bind, "subscription_order_handoffs",
               "ix_subscription_order_handoffs_subscription_id",
               ["subscription_id"])
    _add_index(bind, "subscription_order_handoffs",
               "ix_subscription_order_handoffs_order_id", ["order_id"])
    _add_index(bind, "subscription_order_handoffs",
               "ix_subscription_order_handoffs_status", ["status", "updated_at"])
    if bind.dialect.name == "postgresql":
        op.execute(RLS_SQL)


def downgrade() -> None:
    bind = op.get_bind()
    if OWNERSHIP_TABLE not in sa.inspect(bind).get_table_names():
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
    # A pre-ownership installation has no evidence that this revision created
    # anything.  Keep every application object intact (including this empty
    # marker table) rather than guessing during downgrade.
    if not owned:
        return

    for table in ("subscription_order_handoffs", "subscription_billing_receipts"):
        if not _has_table(table):
            continue
        for index in sa.inspect(bind).get_indexes(table):
            if ("index", index["name"]) in owned:
                op.drop_index(index["name"], table_name=table)
        if ("table", table) in owned:
            op.drop_table(table)
    if _has_table("orders"):
        for index in sa.inspect(bind).get_indexes("orders"):
            if ("index", index["name"]) in owned:
                op.drop_index(index["name"], table_name="orders")
        columns = _columns("orders")
        with op.batch_alter_table("orders") as batch:
            for name in ("subscription_invoice_request_hash",
                         "subscription_billing_period", "subscription_id"):
                if ("column", f"orders.{name}") in owned and name in columns:
                    batch.drop_column(name)
    bind.execute(owned_table.delete().where(owned_table.c.revision == revision))
    if not list(bind.execute(sa.select(owned_table.c.revision).limit(1))):
        op.drop_table(OWNERSHIP_TABLE)
