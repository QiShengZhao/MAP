"""Persist registered signal observations and atomic connector cursors.

Static DDL; historical Thor authority retirement remains thor_0002.
"""
from alembic import op
import sqlalchemy as sa

revision = "thor_0003"
down_revision = "thor_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('thor_connector_checkpoints',
sa.Column('id', sa.String(length=36), nullable=False),
sa.Column('tenant_id', sa.String(length=128), nullable=False),
sa.Column('env', sa.String(length=8), nullable=False),
sa.Column('application_id', sa.String(length=128), nullable=False),
sa.Column('source_id', sa.String(length=128), nullable=False),
sa.Column('connector_id', sa.String(length=128), nullable=False),
sa.Column('owner_fingerprint', sa.String(length=64), nullable=False),
sa.Column('schema_version', sa.Integer(), nullable=False),
sa.Column('published_at', sa.DateTime(), nullable=True),
sa.Column('event_id', sa.String(length=36), nullable=False),
sa.Column('caught_up_at', sa.DateTime(), nullable=True),
sa.Column('updated_at', sa.DateTime(), nullable=False),
sa.CheckConstraint("env IN ('sim','prod')", name='ck_thor_connector_checkpoint_env'),
sa.CheckConstraint('length(tenant_id) > 0 AND length(application_id) > 0 AND length(source_id) > 0', name='ck_thor_connector_checkpoint_scope'),
sa.CheckConstraint('schema_version = 1', name='ck_thor_connector_checkpoint_schema'),
sa.PrimaryKeyConstraint('id'),
sa.UniqueConstraint('tenant_id', 'env', 'application_id', 'source_id', name='uq_thor_connector_checkpoint_scope')
)
    op.execute('ALTER TABLE "thor_connector_checkpoints" ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE "thor_connector_checkpoints" FORCE ROW LEVEL SECURITY')
    op.execute('CREATE POLICY tenant_isolation ON "thor_connector_checkpoints" USING (tenant_id = current_setting(\'app.tenant_id\', true) OR current_setting(\'app.is_service\', true) = \'true\') WITH CHECK (tenant_id = current_setting(\'app.tenant_id\', true) OR current_setting(\'app.is_service\', true) = \'true\')')
    op.create_table('thor_signal_observations',
sa.Column('id', sa.String(length=36), nullable=False),
sa.Column('tenant_id', sa.String(length=128), nullable=False),
sa.Column('env', sa.String(length=8), nullable=False),
sa.Column('application_id', sa.String(length=128), nullable=False),
sa.Column('source_id', sa.String(length=128), nullable=False),
sa.Column('source_event_id', sa.String(length=36), nullable=False),
sa.Column('schema_version', sa.Integer(), nullable=False),
sa.Column('event_type', sa.String(length=64), nullable=False),
sa.Column('payload', sa.JSON(), nullable=False),
sa.Column('content_hash', sa.String(length=64), nullable=False),
sa.Column('occurred_at', sa.DateTime(), nullable=False),
sa.Column('published_at', sa.DateTime(), nullable=False),
sa.Column('ingested_at', sa.DateTime(), nullable=False),
sa.CheckConstraint("env IN ('sim','prod')", name='ck_thor_signal_observation_env'),
sa.CheckConstraint('length(tenant_id) > 0 AND length(application_id) > 0 AND length(source_id) > 0', name='ck_thor_signal_observation_scope'),
sa.CheckConstraint('schema_version = 1', name='ck_thor_signal_observation_schema'),
sa.PrimaryKeyConstraint('id'),
sa.UniqueConstraint('tenant_id', 'env', 'application_id', 'source_id', 'source_event_id', name='uq_thor_signal_observation_source')
)
    op.create_index('ix_thor_signal_observation_window', 'thor_signal_observations', ['tenant_id', 'env', 'application_id', 'source_id', 'occurred_at'], unique=False)
    op.execute('ALTER TABLE "thor_signal_observations" ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE "thor_signal_observations" FORCE ROW LEVEL SECURITY')
    op.execute('CREATE POLICY tenant_isolation ON "thor_signal_observations" USING (tenant_id = current_setting(\'app.tenant_id\', true) OR current_setting(\'app.is_service\', true) = \'true\') WITH CHECK (tenant_id = current_setting(\'app.tenant_id\', true) OR current_setting(\'app.is_service\', true) = \'true\')')


def downgrade() -> None:
    raise RuntimeError("Registered signal history cannot be discarded; restore a verified backup")
