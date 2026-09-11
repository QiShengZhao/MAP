"""Persist schedule restoration links and cancellation audit (ERP-owned)."""
from alembic import op
import sqlalchemy as sa

revision = "0196b"
down_revision = "0196"
branch_labels = None
depends_on = None


def upgrade():
    table = "erp_storefront_publication_schedules"
    inspector = sa.inspect(op.get_bind())
    if table not in inspector.get_table_names():
        return
    columns = {item["name"] for item in inspector.get_columns(table)}
    for name, kind in (("parent_schedule_id", sa.String(36)),
                       ("cancelled_by", sa.String(36)), ("cancelled_at", sa.DateTime())):
        if name not in columns:
            op.add_column(table, sa.Column(name, kind, nullable=True))
    index = "ix_erp_storefront_publication_schedules_parent_schedule_id"
    if index not in {item["name"] for item in inspector.get_indexes(table)}:
        op.create_index(index, table, ["parent_schedule_id"])


def downgrade():
    raise RuntimeError("Preserve schedule associations and cancellation audit; roll back application only")
