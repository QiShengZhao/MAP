"""Additive Support-only conversation schema and dual buyer/seller RLS."""
from sqlalchemy import inspect, text
from MAPstore.backend.domain.support_models import SupportReadState

COLUMNS = {
    'support_tickets': {'buyer_context': "JSON NOT NULL DEFAULT '{}'", 'seller_tenant_id': "VARCHAR(36) NOT NULL DEFAULT ''", 'order_no': "VARCHAR(64) NOT NULL DEFAULT ''", 'customer_name': "VARCHAR(128) NOT NULL DEFAULT ''"},
    'support_messages': {'client_message_id': 'VARCHAR(64)'},
}


def upgrade_support_schema(bind):
    tables = set(inspect(bind).get_table_names())
    if not set(COLUMNS) <= tables:
        raise ValueError('Support base schema is required')
    for table, columns in COLUMNS.items():
        existing = {col['name'] for col in inspect(bind).get_columns(table)}
        for column, ddl in columns.items():
            if column not in existing:
                bind.execute(text(f'ALTER TABLE {table} ADD COLUMN {column} {ddl}'))
    SupportReadState.__table__.create(bind, checkfirst=True)
    bind.execute(text('CREATE INDEX IF NOT EXISTS ix_support_tickets_seller_status ON support_tickets (seller_tenant_id, status)'))
    bind.execute(text('CREATE UNIQUE INDEX IF NOT EXISTS uq_support_message_client ON support_messages (ticket_id, client_message_id)'))
    if bind.dialect.name == 'postgresql':
        policies = {
            'support_tickets': "tenant_id = current_setting('app.tenant_id', true) OR seller_tenant_id = current_setting('app.tenant_id', true)",
            'support_messages': "EXISTS (SELECT 1 FROM support_tickets t WHERE t.id = ticket_id AND (t.tenant_id = current_setting('app.tenant_id', true) OR t.seller_tenant_id = current_setting('app.tenant_id', true)))",
            'support_read_states': "tenant_id = current_setting('app.tenant_id', true)",
        }
        for table, condition in policies.items():
            bind.execute(text(f'ALTER TABLE {table} ENABLE ROW LEVEL SECURITY'))
            bind.execute(text(f'ALTER TABLE {table} FORCE ROW LEVEL SECURITY'))
            # Replace only the canonical application policy; never accumulate an OR bypass.
            names = bind.execute(text('SELECT policyname FROM pg_policies WHERE schemaname=current_schema() AND tablename=:t'), {'t': table}).scalars().all()
            for name in names:
                if name not in ('tenant_isolation', 'tenant_policy'):
                    raise ValueError('unexpected Support RLS policy: ' + name)
                bind.execute(text(f'DROP POLICY "{name}" ON {table}'))
            expression = f"({condition} OR current_setting('app.is_service', true) = 'true')"
            bind.execute(text(f'CREATE POLICY tenant_isolation ON {table} USING {expression} WITH CHECK {expression}'))
            exists = bind.execute(text("SELECT 1 FROM pg_roles WHERE rolname='support_runtime'")).scalar()
            if exists:
                bind.execute(text(f'GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO support_runtime'))


def verify_support_schema(bind):
    inspector = inspect(bind)
    for table, columns in COLUMNS.items():
        assert set(columns) <= {c['name'] for c in inspector.get_columns(table)}, table
    assert 'support_read_states' in inspector.get_table_names()
    assert set(inspector.get_pk_constraint('support_read_states')['constrained_columns']) == {'tenant_id', 'ticket_id', 'user_id'}
    indexes = inspector.get_indexes('support_messages') + inspector.get_unique_constraints('support_messages')
    assert any(row.get('name') == 'uq_support_message_client' for row in indexes)
    if bind.dialect.name == 'postgresql':
        for table in ('support_tickets', 'support_messages', 'support_read_states'):
            row = bind.execute(text('SELECT relrowsecurity,relforcerowsecurity FROM pg_class WHERE oid=to_regclass(:t)'), {'t':table}).one()
            assert row[0] and row[1],table
    return {'tables': ['support_tickets','support_messages','support_read_states'], 'verified': True}
