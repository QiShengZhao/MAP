"""Add buyer-visible shipping SLA and order-value free-shipping rules."""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0154"
down_revision: Union[str, None] = "0153"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_COLUMNS = {
    "free_shipping_threshold_cents": sa.Integer(),
    "free_shipping_max_weight_g": sa.Integer(),
    "handling_business_days": sa.Integer(),
    "transit_min_business_days": sa.Integer(),
    "transit_max_business_days": sa.Integer(),
}


def _has_table() -> bool:
    return sa.inspect(op.get_bind()).has_table("shipping_zones")


def _columns() -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(
        "shipping_zones")}


def upgrade() -> None:
    if not _has_table():
        return
    existing = _columns()
    with op.batch_alter_table("shipping_zones") as batch:
        for name, type_ in _COLUMNS.items():
            if name not in existing:
                batch.add_column(sa.Column(name, type_, nullable=False,
                                           server_default=sa.text("0")))
    # Checks are intentionally named and idempotently inspected so a partially
    # applied migration can be retried safely by deployment tooling.
    checks = {c.get("name") for c in sa.inspect(op.get_bind()).get_check_constraints(
        "shipping_zones")}
    with op.batch_alter_table("shipping_zones") as batch:
        if "ck_shipping_zone_free_threshold_nonnegative" not in checks:
            batch.create_check_constraint(
                "ck_shipping_zone_free_threshold_nonnegative",
                "free_shipping_threshold_cents >= 0 AND free_shipping_max_weight_g >= 0")
        if "ck_shipping_zone_sla_days_nonnegative" not in checks:
            batch.create_check_constraint(
                "ck_shipping_zone_sla_days_nonnegative",
                "handling_business_days >= 0 AND transit_min_business_days >= 0 "
                "AND transit_max_business_days >= 0")
        if "ck_shipping_zone_transit_range" not in checks:
            batch.create_check_constraint(
                "ck_shipping_zone_transit_range",
                "transit_min_business_days <= transit_max_business_days")


def downgrade() -> None:
    if not _has_table():
        return
    checks = {c.get("name") for c in sa.inspect(op.get_bind()).get_check_constraints(
        "shipping_zones")}
    with op.batch_alter_table("shipping_zones") as batch:
        for name in ("ck_shipping_zone_transit_range",
                     "ck_shipping_zone_sla_days_nonnegative",
                     "ck_shipping_zone_free_threshold_nonnegative"):
            if name in checks:
                batch.drop_constraint(name, type_="check")
    existing = _columns()
    with op.batch_alter_table("shipping_zones") as batch:
        for name in reversed(tuple(_COLUMNS)):
            if name in existing:
                batch.drop_column(name)
