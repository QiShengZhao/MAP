"""Support conversation routing, send deduplication and per-operator read cursors."""
revision = '0190'
down_revision = '0189'
branch_labels = None
depends_on = None


def upgrade():
    from alembic import op
    from MAPstore.services.shop_support.schema import upgrade_support_schema
    upgrade_support_schema(op.get_bind())


def downgrade():
    # Never discard read state or deduplication keys during an application rollback.
    raise RuntimeError('Support conversation schema is additive; roll back application images only')
