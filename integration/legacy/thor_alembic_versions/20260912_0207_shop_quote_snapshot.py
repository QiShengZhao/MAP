"""Persist quote-backed checkout facts and complete the current catalog schema."""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0207"
down_revision: Union[str, None] = "0206"
branch_labels: Union[str, Sequence[str], None] = None
depends_on = None


def _add_column_if_missing(bind, table: str, column: sa.Column) -> None:
    inspector = sa.inspect(bind)
    if not inspector.has_table(table):
        return
    names = {item["name"] for item in inspector.get_columns(table)}
    if column.name not in names:
        op.add_column(table, column)


_MARKER_TABLE = "shop_quote_snapshot_0207_objects"


def _has_table(bind, table: str) -> bool:
    return sa.inspect(bind).has_table(table)


def _mark(bind, key: str) -> None:
    bind.execute(sa.text(
        f"INSERT INTO {_MARKER_TABLE} (object_key) VALUES (:key) "
        "ON CONFLICT (object_key) DO NOTHING"),
        {"key": key})


def _marked(bind, key: str) -> bool:
    return bool(bind.execute(sa.text(
        f"SELECT 1 FROM {_MARKER_TABLE} WHERE object_key = :key"),
        {"key": key}).first())


def _drop_column_if_present(bind, table: str, column: str) -> None:
    inspector = sa.inspect(bind)
    if inspector.has_table(table) and column in {
            item["name"] for item in inspector.get_columns(table)}:
        op.drop_column(table, column)


def upgrade() -> None:
    bind = op.get_bind()

    if not _has_table(bind, _MARKER_TABLE):
        op.create_table(
            _MARKER_TABLE,
            sa.Column("object_key", sa.String(128), primary_key=True),
        )
        _mark(bind, "__marker_table_created__")

    def add_column(table: str, column: sa.Column, key: str) -> None:
        inspector = sa.inspect(bind)
        if not inspector.has_table(table):
            return
        if column.name not in {item["name"] for item in inspector.get_columns(table)}:
            op.add_column(table, column)
            _mark(bind, key)
        elif not _marked(bind, key):
            _mark(bind, f"preexisting:{key}")

    # These catalog columns are already part of the current ORM contract. The
    # tail migration makes upgrades from pre-bundle-SKU databases replayable.
    add_column(
        "product_bundle_items",
        sa.Column("variant_id", sa.String(36), nullable=False,
                  server_default=""),
        "column:product_bundle_items.variant_id")
    add_column(
        "products",
        sa.Column("bundle_version", sa.Integer(), nullable=False,
                  server_default="1"),
        "column:products.bundle_version")

    # NULL means brokerage is not quoted. Explicit zero is a confirmed fact.
    add_column(
        "shipping_zones",
        sa.Column("brokerage_fee_cents", sa.Integer(), nullable=True),
        "column:shipping_zones.brokerage_fee_cents")

    # Order owns the immutable quote identity and all facts needed to render or
    # resume the same checkout without consulting mutable tax/catalog state.
    add_column(
        "orders",
        sa.Column("brokerage_fee_cents", sa.Integer(), nullable=False,
                  server_default="0"),
        "column:orders.brokerage_fee_cents")
    add_column(
        "orders",
        sa.Column("quote_id", sa.String(64), nullable=False,
                  server_default=""),
        "column:orders.quote_id")
    add_column(
        "orders",
        sa.Column("quote_snapshot", sa.JSON(), nullable=False,
                  server_default=sa.text("'{}'")),
        "column:orders.quote_snapshot")

    inspector = sa.inspect(bind)
    if inspector.has_table("orders"):
        indexes = {item.get("name") for item in inspector.get_indexes("orders")}
        if "ix_orders_quote_id" not in indexes:
            op.create_index("ix_orders_quote_id", "orders", ["quote_id"])
            _mark(bind, "index:orders.ix_orders_quote_id")

    # 0097 created a three-column unique constraint. Replace it with the
    # variant-aware identity, but remember whether this migration actually
    # changed the schema so downgrade never removes a pre-existing object.
    if inspector.has_table("product_bundle_items"):
        uniques = {
            item.get("name"): tuple(item.get("column_names") or [])
            for item in inspector.get_unique_constraints("product_bundle_items")
        }
        old_name = "uq_product_bundle_items_tenant_parent_child"
        new_columns = ("tenant_id", "parent_id", "child_id", "variant_id")
        if old_name in uniques and uniques[old_name] != new_columns:
            with op.batch_alter_table("product_bundle_items") as batch:
                batch.drop_constraint(old_name, type_="unique")
                batch.create_unique_constraint(old_name, list(new_columns))
            _mark(bind, "unique:product_bundle_items.replaced")


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not _has_table(bind, _MARKER_TABLE):
        # A database that predates the marker-aware form is not safe to
        # downgrade automatically: it may contain objects this migration did
        # not create. Leave it untouched and fail closed.
        raise RuntimeError("0207 ownership marker is missing; refusing downgrade")
    preexisting = bind.execute(sa.text(
        f"SELECT object_key FROM {_MARKER_TABLE} "
        "WHERE object_key LIKE 'preexisting:%' ORDER BY object_key"
    )).scalars().all()
    if preexisting:
        raise RuntimeError(
            "0207 ownership marker records pre-existing same-named objects; "
            f"refusing downgrade: {preexisting}"
        )
    if inspector.has_table("orders") and _marked(bind, "index:orders.ix_orders_quote_id"):
        indexes = {item.get("name") for item in inspector.get_indexes("orders")}
        if "ix_orders_quote_id" in indexes:
            op.drop_index("ix_orders_quote_id", table_name="orders")
    if (_has_table(bind, "product_bundle_items")
            and _marked(bind, "unique:product_bundle_items.replaced")):
        with op.batch_alter_table("product_bundle_items") as batch:
            batch.drop_constraint("uq_product_bundle_items_tenant_parent_child",
                                 type_="unique")
            batch.create_unique_constraint(
                "uq_product_bundle_items_tenant_parent_child",
                ["tenant_id", "parent_id", "child_id"])
    for table, column in (
            ("orders", "quote_snapshot"),
            ("orders", "quote_id"),
            ("orders", "brokerage_fee_cents"),
            ("shipping_zones", "brokerage_fee_cents"),
            ("products", "bundle_version"),
            ("product_bundle_items", "variant_id")):
        if _marked(bind, f"column:{table}.{column}"):
            _drop_column_if_present(bind, table, column)
    if _marked(bind, "__marker_table_created__"):
        op.drop_table(_MARKER_TABLE)
