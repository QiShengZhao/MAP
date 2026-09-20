"""Persist authoritative product and purchase-order trade facts."""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0183"
down_revision: Union[str, None] = "0182"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_PRODUCTS = "products"
_PURCHASE_ORDERS = "erp_purchase_orders"
_PRODUCT_HS_CHECK = "ck_products_hs_code_length"
_PRODUCT_ORIGIN_CHECK = "ck_products_country_of_origin_alpha2"
_PURCHASE_CURRENCY_CHECK = "ck_erp_purchase_orders_currency_alpha3"


def _has_table(table: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(table)


def _columns(table: str) -> set[str]:
    return {
        str(column["name"])
        for column in sa.inspect(op.get_bind()).get_columns(table)
    }


def _checks(table: str) -> set[str]:
    return {
        str(check["name"])
        for check in sa.inspect(op.get_bind()).get_check_constraints(table)
        if check.get("name")
    }


def _upgrade_products() -> None:
    if not _has_table(_PRODUCTS):
        return
    columns = _columns(_PRODUCTS)
    if "hs_code" not in columns:
        op.add_column(
            _PRODUCTS, sa.Column("hs_code", sa.String(10), nullable=True))
    if "country_of_origin" not in columns:
        op.add_column(
            _PRODUCTS,
            sa.Column("country_of_origin", sa.String(2), nullable=True),
        )

    # Existing rows intentionally remain NULL: customs facts must be supplied
    # by the merchant and must never be guessed during a migration.
    checks = _checks(_PRODUCTS)
    with op.batch_alter_table(_PRODUCTS) as batch:
        if _PRODUCT_HS_CHECK not in checks:
            batch.create_check_constraint(
                _PRODUCT_HS_CHECK,
                "hs_code IS NULL OR (length(hs_code) BETWEEN 6 AND 10)",
            )
        if _PRODUCT_ORIGIN_CHECK not in checks:
            batch.create_check_constraint(
                _PRODUCT_ORIGIN_CHECK,
                "country_of_origin IS NULL OR "
                "(length(country_of_origin) = 2 AND "
                "country_of_origin = upper(country_of_origin))",
            )


def _upgrade_purchase_orders() -> None:
    if not _has_table(_PURCHASE_ORDERS):
        return
    if "currency" not in _columns(_PURCHASE_ORDERS):
        op.add_column(
            _PURCHASE_ORDERS,
            sa.Column("currency", sa.String(3), nullable=True),
        )
    checks = _checks(_PURCHASE_ORDERS)
    if _PURCHASE_CURRENCY_CHECK not in checks:
        with op.batch_alter_table(_PURCHASE_ORDERS) as batch:
            batch.create_check_constraint(
                _PURCHASE_CURRENCY_CHECK,
                "currency IS NULL OR "
                "(length(currency) = 3 AND currency = upper(currency))",
            )


def upgrade() -> None:
    # A single revision runs safely against both the split Catalog database
    # and the split ERP database; absent owner tables are intentionally skipped.
    _upgrade_products()
    _upgrade_purchase_orders()


def downgrade() -> None:
    if _has_table(_PURCHASE_ORDERS):
        checks = _checks(_PURCHASE_ORDERS)
        with op.batch_alter_table(_PURCHASE_ORDERS) as batch:
            if _PURCHASE_CURRENCY_CHECK in checks:
                batch.drop_constraint(_PURCHASE_CURRENCY_CHECK, type_="check")
            if "currency" in _columns(_PURCHASE_ORDERS):
                batch.drop_column("currency")

    if _has_table(_PRODUCTS):
        checks = _checks(_PRODUCTS)
        columns = _columns(_PRODUCTS)
        with op.batch_alter_table(_PRODUCTS) as batch:
            if _PRODUCT_ORIGIN_CHECK in checks:
                batch.drop_constraint(_PRODUCT_ORIGIN_CHECK, type_="check")
            if _PRODUCT_HS_CHECK in checks:
                batch.drop_constraint(_PRODUCT_HS_CHECK, type_="check")
            if "country_of_origin" in columns:
                batch.drop_column("country_of_origin")
            if "hs_code" in columns:
                batch.drop_column("hs_code")
