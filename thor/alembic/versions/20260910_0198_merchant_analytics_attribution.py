"""Add immutable seller attribution for verified browser analytics events."""
from alembic import op
import sqlalchemy as sa


revision = "0198"
down_revision = "0197"
branch_labels = None
depends_on = None


def upgrade():
    table = "analytics_events"
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(table):
        raise RuntimeError("analytics_events authority is missing")
    columns = {column["name"] for column in inspector.get_columns(table)}
    if "seller_tenant_id" not in columns:
        with op.batch_alter_table(table) as batch:
            batch.add_column(sa.Column("seller_tenant_id", sa.String(36), nullable=True))
    indexes = {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(table)}
    if "ix_analytics_events_seller_funnel_window" not in indexes:
        op.create_index("ix_analytics_events_seller_funnel_window", table,
                        ["seller_tenant_id", "env", "source", "event", "consent",
                         "occurred_at"])


def downgrade():
    table = "analytics_events"
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(table):
        return
    indexes = {index["name"] for index in inspector.get_indexes(table)}
    if "ix_analytics_events_seller_funnel_window" in indexes:
        op.drop_index("ix_analytics_events_seller_funnel_window", table_name=table)
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}
    if "seller_tenant_id" in columns:
        with op.batch_alter_table(table) as batch:
            batch.drop_column("seller_tenant_id")
