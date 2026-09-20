"""Curated canonical products and exact seller offers, owned by Catalog."""
from sqlalchemy import inspect, text
from MAPstore.backend.domain.catalog_models import MarketplaceProduct, MarketplaceOffer
revision = '0189'
down_revision = '0188'
branch_labels = None
depends_on = None


def upgrade():
    from alembic import op
    bind = op.get_bind()
    for model in (MarketplaceProduct, MarketplaceOffer):
        model.__table__.create(bind, checkfirst=True)
        if bind.dialect.name == 'postgresql':
            table = model.__tablename__
            bind.execute(text(f'ALTER TABLE {table} ENABLE ROW LEVEL SECURITY'))
            bind.execute(text(f'ALTER TABLE {table} FORCE ROW LEVEL SECURITY'))
            bind.execute(text(f'DROP POLICY IF EXISTS tenant_isolation ON {table}'))
            bind.execute(text(f"CREATE POLICY tenant_isolation ON {table} USING (tenant_id = current_setting('app.tenant_id', true) OR current_setting('app.is_service', true) = 'true')"))


def downgrade():
    from alembic import op
    for model in (MarketplaceOffer, MarketplaceProduct):
        model.__table__.drop(op.get_bind(), checkfirst=True)
