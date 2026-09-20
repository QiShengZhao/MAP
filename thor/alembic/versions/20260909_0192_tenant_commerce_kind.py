"""Add an explicit tenant commerce ownership kind.

The old ``platform`` slug represented one canonical store, but was not a
stable authorization boundary for additional platform-owned stores.  Existing
rows are classified once here; runtime identity resolution uses the persisted
kind thereafter.
"""
from alembic import op
import sqlalchemy as sa


revision = "0192"
down_revision = "0191"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_columns = {c["name"] for c in inspector.get_columns("tenants")}
    if "commerce_kind" in existing_columns:
        return
    op.add_column(
        "tenants",
        sa.Column("commerce_kind", sa.String(length=24),
                  nullable=True, server_default="merchant"),
    )
    # Canonical platform tenant is the only legacy signal allowed in the
    # migration.  Every other existing tenant is explicitly merchant-owned.
    op.execute(sa.text(
        "UPDATE tenants SET commerce_kind = 'self_operated' "
        "WHERE lower(slug) = 'platform'"))
    op.execute(sa.text(
        "UPDATE tenants SET commerce_kind = 'merchant' "
        "WHERE commerce_kind IS NULL"))
    with op.batch_alter_table("tenants") as batch:
        batch.alter_column("commerce_kind", nullable=False,
                           server_default="merchant")
        batch.create_check_constraint(
            "ck_tenants_commerce_kind",
            "commerce_kind IN ('merchant', 'self_operated')")
        batch.create_index("ix_tenants_commerce_kind", ["commerce_kind"])


def downgrade():
    with op.batch_alter_table("tenants") as batch:
        batch.drop_index("ix_tenants_commerce_kind")
        batch.drop_constraint("ck_tenants_commerce_kind", type_="check")
        batch.drop_column("commerce_kind")
