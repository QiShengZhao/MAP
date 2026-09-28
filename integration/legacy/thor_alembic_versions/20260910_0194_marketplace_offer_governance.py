"""Append immutable curator history and review snapshots to marketplace offers."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

from MAPstore.backend.domain.catalog_models import MarketplaceOfferAudit


revision = '0194'
down_revision = '0193'
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    columns = {column['name'] for column in inspect(bind).get_columns('marketplace_offers')}
    if 'source_snapshot' not in columns:
        op.add_column(
            'marketplace_offers',
            sa.Column('source_snapshot', sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
        )
    MarketplaceOfferAudit.__table__.create(bind, checkfirst=True)
    if bind.dialect.name == 'postgresql':
        table = MarketplaceOfferAudit.__tablename__
        bind.execute(sa.text(f'ALTER TABLE {table} ENABLE ROW LEVEL SECURITY'))
        bind.execute(sa.text(f'ALTER TABLE {table} FORCE ROW LEVEL SECURITY'))
        bind.execute(sa.text(f'DROP POLICY IF EXISTS tenant_isolation ON {table}'))
        bind.execute(sa.text(
            f"CREATE POLICY tenant_isolation ON {table} USING "
            "(tenant_id = current_setting('app.tenant_id', true) OR "
            "current_setting('app.is_service', true) = 'true')"))


def downgrade():
    bind = op.get_bind()
    MarketplaceOfferAudit.__table__.drop(bind, checkfirst=True)
    columns = {column['name'] for column in inspect(bind).get_columns('marketplace_offers')}
    if 'source_snapshot' in columns:
        with op.batch_alter_table('marketplace_offers') as batch:
            batch.drop_column('source_snapshot')
