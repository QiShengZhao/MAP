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
    columns = {column["name"]: column for column in inspector.get_columns("tenants")}
    # 0001 creates tables from the current ORM metadata.  New empty databases
    # can therefore already contain this column, while deployed pre-0192
    # databases do not.  Preserve the historical result without replaying DDL.
    if "commerce_kind" not in columns:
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
    inspector = sa.inspect(bind)
    check_names = {
        item["name"] for item in inspector.get_check_constraints("tenants")
        if item.get("name")
    }
    index_names = {
        item["name"] for item in inspector.get_indexes("tenants")
        if item.get("name")
    }
    with op.batch_alter_table("tenants") as batch:
        batch.alter_column("commerce_kind", nullable=False,
                           server_default="merchant")
        if "ck_tenants_commerce_kind" not in check_names:
            batch.create_check_constraint(
                "ck_tenants_commerce_kind",
                "commerce_kind IN ('merchant', 'self_operated')")
        if "ix_tenants_commerce_kind" not in index_names:
            batch.create_index("ix_tenants_commerce_kind", ["commerce_kind"])


def downgrade():
    with op.batch_alter_table("tenants") as batch:
        batch.drop_index("ix_tenants_commerce_kind")
        batch.drop_constraint("ck_tenants_commerce_kind", type_="check")
        batch.drop_column("commerce_kind")
