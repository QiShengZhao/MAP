"""Additive Support-only conversation schema and dual buyer/seller RLS."""
import re

from sqlalchemy import inspect, text
from MAPstore.backend.domain.support_models import SupportReadState

COLUMNS = {
    'support_tickets': {'buyer_context': "JSON NOT NULL DEFAULT '{}'", 'seller_tenant_id': "VARCHAR(36) NOT NULL DEFAULT ''", 'order_no': "VARCHAR(64) NOT NULL DEFAULT ''", 'customer_name': "VARCHAR(128) NOT NULL DEFAULT ''"},
    'support_messages': {'client_message_id': 'VARCHAR(64)'},
}

_CANONICAL_POLICY_NAMES = {'tenant_isolation', 'tenant_policy'}


def _policy_fingerprint(expression, *, outer_table=None):
    """Normalize harmless PostgreSQL deparse differences conservatively.

    ``pg_policies`` returns ``pg_get_expr`` output rather than the original
    CREATE POLICY text. PostgreSQL may add casts to function expressions and
    qualify Support tables, so equivalent historical policies can differ
    textually. This deliberately normalizes only known display-only casts,
    whitespace, and redundant grouping around an atomic comparison. The only
    column qualification accepted here is PostgreSQL's known outer
    ``support_messages.ticket_id`` deparse for this Support policy. Boolean
    structure, identifiers, literals, table names, and subqueries remain part
    of the fingerprint so a different tenant boundary still fails closed.
    """
    value = str(expression or '').lower()
    value = re.sub(r'"([^"]+)"', lambda match: match.group(1).replace('""', '"'), value)
    if outer_table == 'support_messages':
        value = re.sub(r'\bsupport_messages\.ticket_id\b', 'ticket_id', value)
    value = re.sub(
        r'::(?:pg_catalog\.)?(?:text|character varying|varchar|boolean)\b',
        '', value)
    value = re.sub(r'\(([a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*)\)', r'\1', value)
    value = re.sub(r'\((tenant_id|seller_tenant_id|ticket_id)\)', r'\1', value)
    value = re.sub(r'\s+', '', value)
    while True:
        changed = False
        index = 0
        while index < len(value):
            if value[index] != '(':
                index += 1
                continue
            depth = 1
            end = index + 1
            while end < len(value) and depth:
                if value[end] == '(':
                    depth += 1
                elif value[end] == ')':
                    depth -= 1
                end += 1
            if depth:
                break
            inner = value[index + 1:end - 1]
            skeleton = re.sub(r'\([^()]*\)', '()', inner)
            if '=' in skeleton and not re.search(r'(?:^|[^a-z])(and|or)(?:$|[^a-z])', skeleton):
                value = value[:index] + inner + value[end:]
                changed = True
                break
            index += 1
        if not changed:
            break
    while True:
        simplified = re.sub(r'\(([^()]*=[^()]*)\)', r'\1', value)
        if simplified == value:
            break
        value = simplified
    while value.startswith('(') and value.endswith(')'):
        depth = 0
        closes_at = None
        for index, char in enumerate(value):
            if char == '(':
                depth += 1
            elif char == ')':
                depth -= 1
                if depth == 0:
                    closes_at = index
                    break
        if closes_at != len(value) - 1:
            break
        value = value[1:-1]
    return value


def _resolved_table(bind, table):
    schema = bind.execute(text(
        "SELECT n.nspname FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE c.oid = to_regclass(:table)"), {'table': table}).scalar_one_or_none()
    if not schema:
        raise ValueError('Support table cannot be resolved: ' + table)
    quote = bind.dialect.identifier_preparer.quote
    return schema, f'{quote(schema)}.{quote(table)}'


def _policy_rows(bind, table):
    schema, qualified_table = _resolved_table(bind, table)
    rows = bind.execute(text(
        'SELECT policyname, qual, with_check FROM pg_policies '
        'WHERE schemaname = :schema AND tablename = :table '
        'ORDER BY policyname'), {'schema': schema, 'table': table}).mappings().all()
    return rows, qualified_table


def _ensure_policy(bind, table, condition, legacy_condition=None):
    """Install or reuse one verified Support policy, failing on ambiguity."""
    expected = f'({condition} OR current_setting(\'app.is_service\', true) = \'true\')'
    expected_fp = _policy_fingerprint(expected)
    rows, qualified_table = _policy_rows(bind, table)
    unexpected = [row['policyname'] for row in rows
                  if row['policyname'] not in _CANONICAL_POLICY_NAMES]
    if unexpected:
        raise ValueError('unexpected Support RLS policy: ' + ', '.join(unexpected))
    if len(rows) > 1:
        raise ValueError('ambiguous Support RLS policies on ' + table)
    if rows:
        row = rows[0]
        actual = (_policy_fingerprint(row['qual'], outer_table=table),
                  _policy_fingerprint(row['with_check'], outer_table=table))
        if actual == (expected_fp, expected_fp):
            return
        if legacy_condition is not None:
            legacy = _policy_fingerprint(
                f'({legacy_condition} OR current_setting(\'app.is_service\', true) = \'true\')')
            if actual == (legacy, legacy):
                bind.execute(text(
                    f'DROP POLICY "{row["policyname"]}" ON {qualified_table}'))
            else:
                raise ValueError('Support RLS policy definition mismatch on ' + table)
        else:
            raise ValueError('Support RLS policy definition mismatch on ' + table)
    bind.execute(text(
        f'CREATE POLICY tenant_isolation ON {qualified_table} USING {expected} '
        f'WITH CHECK {expected}'))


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
        legacy = {
            'support_tickets': "tenant_id = current_setting('app.tenant_id', true)",
            'support_messages': "tenant_id = current_setting('app.tenant_id', true)",
            'support_read_states': None,
        }
        for table, condition in policies.items():
            bind.execute(text(f'ALTER TABLE {table} ENABLE ROW LEVEL SECURITY'))
            bind.execute(text(f'ALTER TABLE {table} FORCE ROW LEVEL SECURITY'))
            _ensure_policy(bind, table, condition, legacy[table])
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
