"""Add Commerce order authority/audits; immutable owner-local DDL."""
from alembic import op
import sqlalchemy as sa

revision = "commerce_order_0002"
down_revision = "commerce_order_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('order_management_audits',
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
sa.CheckConstraint("actor_kind = 'user' AND length(actor_id) BETWEEN 1 AND 36 AND length(tenant_id) BETWEEN 1 AND 36", name='ck_order_management_audit_identity'),
sa.CheckConstraint("target_owner = 'order'", name='ck_order_management_audit_owner'),
sa.PrimaryKeyConstraint('id')
)
    op.create_index('ix_order_management_audit_tenant_created', 'order_management_audits', ['tenant_id', 'created_at', 'id'], unique=False)
    op.execute('ALTER TABLE "order_management_audits" ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE "order_management_audits" FORCE ROW LEVEL SECURITY')
    op.execute('CREATE POLICY tenant_isolation ON "order_management_audits" USING (tenant_id = current_setting(\'app.tenant_id\', true) OR current_setting(\'app.is_service\', true) = \'true\') WITH CHECK (tenant_id = current_setting(\'app.tenant_id\', true) OR current_setting(\'app.is_service\', true) = \'true\')')
    op.execute("CREATE FUNCTION order_management_audits_immutable() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'immutable Commerce audit'; END; $$")
    op.execute('CREATE TRIGGER order_management_audits_immutable BEFORE UPDATE OR DELETE ON "order_management_audits" FOR EACH ROW EXECUTE FUNCTION order_management_audits_immutable()')


def downgrade() -> None:
    raise RuntimeError("Commerce authority/audit rollback would discard history; restore a verified backup")
