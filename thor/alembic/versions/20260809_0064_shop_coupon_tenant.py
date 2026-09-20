"""Scope shop coupons to the owning tenant.

Revision ID: 0064
Revises: 0063
Create Date: 2026-08-09
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect


revision: str = "0064"
down_revision: Union[str, None] = "0063"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    columns = {c["name"] for c in inspect(bind).get_columns("shop_coupons")}
    if "tenant_id" not in columns:
        op.add_column("shop_coupons", sa.Column(
            "tenant_id", sa.String(36), nullable=False, server_default=""))
        op.create_index("ix_shop_coupons_tenant_id", "shop_coupons",
                        ["tenant_id"])
    # Existing coupons belong to the platform shop in the pre-ERP schema.
    op.execute(sa.text(
        "UPDATE shop_coupons SET tenant_id = "
        "(SELECT id FROM tenants WHERE slug = 'platform') "
        "WHERE tenant_id = '' AND EXISTS "
        "(SELECT 1 FROM tenants WHERE slug = 'platform')"
    ))
    insp = inspect(bind)
    for index in insp.get_indexes("shop_coupons"):
        if index.get("unique") and index.get("column_names") == ["code"]:
            op.drop_index(index["name"], table_name="shop_coupons")
    for constraint in insp.get_unique_constraints("shop_coupons"):
        if constraint.get("name") and constraint.get("column_names") == ["code"]:
            op.drop_constraint(constraint["name"], "shop_coupons",
                              type_="unique")
    if not any(
        c.get("column_names") == ["tenant_id", "code"]
        for c in inspect(bind).get_unique_constraints("shop_coupons")
    ):
        op.create_index("uq_shop_coupons_tenant_code", "shop_coupons",
                        ["tenant_id", "code"], unique=True)


def downgrade() -> None:
    bind = op.get_bind()
    indexes = {idx["name"] for idx in inspect(bind).get_indexes("shop_coupons")}
    if "uq_shop_coupons_tenant_code" in indexes:
        op.drop_index("uq_shop_coupons_tenant_code", table_name="shop_coupons")
    if "ix_shop_coupons_tenant_id" in indexes:
        op.drop_index("ix_shop_coupons_tenant_id", table_name="shop_coupons")
    if "tenant_id" in {c["name"] for c in inspect(bind).get_columns("shop_coupons")}:
        op.drop_column("shop_coupons", "tenant_id")
