"""Index normalized Catalog attribute values for buyer discovery filters."""

from alembic import op


revision = "0200"
down_revision = "0199"
branch_labels = None
depends_on = None

INDEX_NAME = "ix_shop_catalog_product_attr_value"


def upgrade():
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute(f"""
        CREATE INDEX IF NOT EXISTS {INDEX_NAME}
        ON product_attributes (
            tenant_id,
            attribute_def_id,
            (lower(btrim(value_json ->> 'value'))),
            product_id
        )
    """)


def downgrade():
    if op.get_bind().dialect.name == "postgresql":
        op.execute(f"DROP INDEX IF EXISTS {INDEX_NAME}")
