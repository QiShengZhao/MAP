"""Buyer conversation context and immutable routing snapshots."""
revision='0191'
down_revision='0190'
branch_labels=None
depends_on=None

def upgrade():
    from alembic import op
    from MAPstore.services.shop_support.schema import upgrade_support_schema
    upgrade_support_schema(op.get_bind())

def downgrade():
    raise RuntimeError('Keep additive buyer conversation context when rolling back the application')
