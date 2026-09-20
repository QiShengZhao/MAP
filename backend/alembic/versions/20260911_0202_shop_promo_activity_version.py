"""Add optimistic versioning for storefront promotion activities."""
from alembic import op
import sqlalchemy as sa


revision = "0202"
down_revision = "0201"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    table = "shop_promo_rules"
    if table not in inspector.get_table_names():
        return
    columns = {item["name"] for item in inspector.get_columns(table)}
    if "version" not in columns:
        op.add_column(table, sa.Column("version", sa.Integer(), nullable=False,
                                       server_default="1"))
        op.alter_column(table, "version", server_default=None)


def downgrade():
    raise RuntimeError("Promotion activity versions are a concurrency safety boundary; roll back application code only")
