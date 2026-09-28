"""Add Commerce catalog authority/audits; immutable owner-local DDL."""
from alembic import op
import sqlalchemy as sa

revision = "commerce_catalog_0002"
down_revision = "commerce_catalog_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('seller_shops',
sa.Column('id', sa.String(length=36), nullable=False),
sa.Column('tenant_id', sa.String(length=36), nullable=False),
sa.Column('store_name', sa.String(length=128), nullable=False),
sa.Column('store_slug', sa.String(length=64), nullable=False),
sa.Column('store_logo', sa.String(length=512), nullable=False),
sa.Column('names', sa.JSON(), nullable=False),
sa.Column('description', sa.Text(), nullable=False),
sa.Column('status', sa.String(length=24), nullable=False),
sa.Column('commission_rate_bps', sa.Integer(), nullable=False),
sa.Column('contact_email', sa.String(length=255), nullable=False),
sa.Column('commerce_kind', sa.String(length=24), server_default='merchant', nullable=False),
sa.Column('version', sa.Integer(), server_default='1', nullable=False),
sa.Column('created_at', sa.DateTime(), nullable=False),
sa.Column('updated_at', sa.DateTime(), nullable=False),
sa.CheckConstraint("commerce_kind <> 'self_operated' OR commission_rate_bps = 0", name='ck_seller_shops_self_commission'),
sa.CheckConstraint("commerce_kind IN ('merchant','self_operated')", name='ck_seller_shops_kind'),
sa.CheckConstraint("status IN ('apply','approved','active','rejected','suspended')", name='ck_seller_shops_status'),
sa.CheckConstraint('commission_rate_bps BETWEEN 0 AND 10000', name='ck_seller_shops_commission'),
sa.CheckConstraint('version > 0', name='ck_seller_shops_version'),
sa.PrimaryKeyConstraint('id'),
sa.UniqueConstraint('store_slug')
)
    op.create_index(op.f('ix_seller_shops_status'), 'seller_shops', ['status'], unique=False)
    op.create_index(op.f('ix_seller_shops_tenant_id'), 'seller_shops', ['tenant_id'], unique=True)
    op.execute('ALTER TABLE "seller_shops" ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE "seller_shops" FORCE ROW LEVEL SECURITY')
    op.execute('CREATE POLICY tenant_isolation ON "seller_shops" USING (tenant_id = current_setting(\'app.tenant_id\', true) OR current_setting(\'app.is_service\', true) = \'true\') WITH CHECK (tenant_id = current_setting(\'app.tenant_id\', true) OR current_setting(\'app.is_service\', true) = \'true\')')
    op.create_table('seller_shop_events',
sa.Column('id', sa.String(length=36), nullable=False),
sa.Column('tenant_id', sa.String(length=36), nullable=False),
sa.Column('shop_id', sa.String(length=36), nullable=False),
sa.Column('actor_id', sa.String(length=128), nullable=False),
sa.Column('actor_kind', sa.String(length=24), nullable=False),
sa.Column('action', sa.String(length=64), nullable=False),
sa.Column('before', sa.JSON(), nullable=False),
sa.Column('after', sa.JSON(), nullable=False),
sa.Column('request_id', sa.String(length=128), nullable=False),
sa.Column('created_at', sa.DateTime(), nullable=False),
sa.PrimaryKeyConstraint('id')
)
    op.create_index(op.f('ix_seller_shop_events_created_at'), 'seller_shop_events', ['created_at'], unique=False)
    op.create_index(op.f('ix_seller_shop_events_shop_id'), 'seller_shop_events', ['shop_id'], unique=False)
    op.create_index(op.f('ix_seller_shop_events_tenant_id'), 'seller_shop_events', ['tenant_id'], unique=False)
    op.execute('ALTER TABLE "seller_shop_events" ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE "seller_shop_events" FORCE ROW LEVEL SECURITY')
    op.execute('CREATE POLICY tenant_isolation ON "seller_shop_events" USING (tenant_id = current_setting(\'app.tenant_id\', true) OR current_setting(\'app.is_service\', true) = \'true\') WITH CHECK (tenant_id = current_setting(\'app.tenant_id\', true) OR current_setting(\'app.is_service\', true) = \'true\')')
    op.execute("CREATE FUNCTION seller_shop_events_immutable() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'immutable Commerce audit'; END; $$")
    op.execute('CREATE TRIGGER seller_shop_events_immutable BEFORE UPDATE OR DELETE ON "seller_shop_events" FOR EACH ROW EXECUTE FUNCTION seller_shop_events_immutable()')
    op.create_table('catalog_management_audits',
sa.Column('id', sa.String(length=36), nullable=False),
sa.Column('tenant_id', sa.String(length=36), nullable=False),
sa.Column('actor_id', sa.String(length=36), nullable=False),
sa.Column('actor_kind', sa.String(length=24), nullable=False),
sa.Column('target_owner', sa.String(length=16), nullable=False),
sa.Column('method', sa.String(length=8), nullable=False),
sa.Column('action', sa.String(length=128), nullable=False),
sa.Column('request_id', sa.String(length=128), nullable=False),
sa.Column('operations', sa.JSON(), nullable=False),
sa.Column('created_at', sa.DateTime(), nullable=False),
sa.CheckConstraint("actor_kind = 'user' AND length(actor_id) BETWEEN 1 AND 36 AND length(tenant_id) BETWEEN 1 AND 36", name='ck_catalog_management_audit_identity'),
sa.CheckConstraint("target_owner = 'catalog'", name='ck_catalog_management_audit_owner'),
sa.PrimaryKeyConstraint('id')
)
    op.create_index('ix_catalog_management_audit_tenant_created', 'catalog_management_audits', ['tenant_id', 'created_at', 'id'], unique=False)
    op.execute('ALTER TABLE "catalog_management_audits" ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE "catalog_management_audits" FORCE ROW LEVEL SECURITY')
    op.execute('CREATE POLICY tenant_isolation ON "catalog_management_audits" USING (tenant_id = current_setting(\'app.tenant_id\', true) OR current_setting(\'app.is_service\', true) = \'true\') WITH CHECK (tenant_id = current_setting(\'app.tenant_id\', true) OR current_setting(\'app.is_service\', true) = \'true\')')
    op.execute("CREATE FUNCTION catalog_management_audits_immutable() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'immutable Commerce audit'; END; $$")
    op.execute('CREATE TRIGGER catalog_management_audits_immutable BEFORE UPDATE OR DELETE ON "catalog_management_audits" FOR EACH ROW EXECUTE FUNCTION catalog_management_audits_immutable()')


def downgrade() -> None:
    raise RuntimeError("Commerce authority/audit rollback would discard history; restore a verified backup")
