"""Persist anonymous storefront analytics consent receipts in Order."""
from alembic import op
import sqlalchemy as sa


revision = "0197"
down_revision = "0196b"
branch_labels = None
depends_on = None


def upgrade():
    table = "shop_analytics_consent_receipts"
    inspector = sa.inspect(op.get_bind())
    if table in inspector.get_table_names():
        return
    op.create_table(
        table,
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="denied"),
        sa.Column("policy_version", sa.String(32), nullable=False,
                  server_default="shop-analytics-v1"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint("status IN ('granted', 'denied')",
                           name="ck_shop_analytics_consent_status"),
        sa.UniqueConstraint("token_hash", name="uq_shop_analytics_consent_token_hash"),
    )
    op.create_index("ix_shop_analytics_consent_status_updated", table,
                    ["status", "updated_at"])


def downgrade():
    raise RuntimeError("Preserve analytics consent withdrawal receipts; roll back application only")
