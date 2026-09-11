"""二期批次 E · E4 亚太支付/税务/承运商路由。"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect, text

from thor_platform.db import RLS_SQL

revision: str = "0105"
down_revision: Union[str, None] = "0104"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(name: str) -> bool:
    return inspect(op.get_bind()).has_table(name)


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_table("payment_methods"):
        op.create_table(
            "payment_methods",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
            sa.Column("code", sa.String(32), nullable=False),
            sa.Column("display_name", sa.String(128), nullable=False,
                      server_default=""),
            sa.Column("kind", sa.String(24), nullable=False,
                      server_default="wallet"),
            sa.Column("countries", sa.JSON(), nullable=False),
            sa.Column("currencies", sa.JSON(), nullable=False),
            sa.Column("cod", sa.Boolean(), nullable=False,
                      server_default=sa.false()),
            sa.Column("enabled", sa.Boolean(), nullable=False,
                      server_default=sa.true()),
            sa.Column("config", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("tenant_id", "code",
                                name="uq_payment_methods_tenant_code"),
        )
    if not _has_table("apac_tax_rules"):
        op.create_table(
            "apac_tax_rules",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
            sa.Column("country", sa.String(2), nullable=False, index=True),
            sa.Column("regime", sa.String(16), nullable=False, index=True),
            sa.Column("rate_bps", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("de_minimis_cents", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("registration_threshold_cents", sa.Integer(),
                      nullable=False, server_default="0"),
            sa.Column("reverse_charge", sa.Boolean(), nullable=False,
                      server_default=sa.false()),
            sa.Column("invoice_required", sa.Boolean(), nullable=False,
                      server_default=sa.false()),
            sa.Column("effective_from", sa.DateTime(), nullable=True),
            sa.Column("effective_to", sa.DateTime(), nullable=True),
            sa.Column("notes", sa.String(255), nullable=False,
                      server_default=""),
            sa.Column("active", sa.Boolean(), nullable=False,
                      server_default=sa.true()),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("tenant_id", "country", "regime",
                                name="uq_apac_tax_rules_tenant_country_regime"),
        )
    if not _has_table("apac_carrier_routes"):
        op.create_table(
            "apac_carrier_routes",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
            sa.Column("country", sa.String(2), nullable=False, index=True),
            sa.Column("carrier_code", sa.String(32), nullable=False,
                      index=True),
            sa.Column("service_level", sa.String(32), nullable=False,
                      server_default="standard"),
            sa.Column("priority", sa.Integer(), nullable=False,
                      server_default="100"),
            sa.Column("cod_supported", sa.Boolean(), nullable=False,
                      server_default=sa.false()),
            sa.Column("active", sa.Boolean(), nullable=False,
                      server_default=sa.true()),
            sa.Column("config", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("tenant_id", "country", "carrier_code",
                                "service_level",
                                name="uq_apac_carrier_routes_tenant_route"),
        )
    if bind.dialect.name == "postgresql":
        op.execute(text(RLS_SQL))


def downgrade() -> None:
    bind = op.get_bind()
    for name in ("apac_carrier_routes", "apac_tax_rules", "payment_methods"):
        if inspect(bind).has_table(name):
            op.drop_table(name)
