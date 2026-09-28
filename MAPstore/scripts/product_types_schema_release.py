"""Additive, explicitly scoped Catalog/Order/ERP product-type release gate.

Accept dedicated admin URLs only. Run before application rollout; old images
can read the additive schema, so rollback never requires dropping sales data.
"""
from __future__ import annotations
import argparse
import asyncio
import json
import os
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.schema import CreateColumn, CreateTable
from MAPstore.scripts.commerce_schema_release import Base, _url_identity
from MAPstore.core.db_bindings import tables_of
from MAPstore.core.owned_schema import apply_owner_scoped_rls
from MAPstore.scripts.commerce_migrate import verify_owner_policy_security

COLUMNS = {
    'catalog': {'products': ('sale_policy', 'sale_review', 'preorder_reserved'), 'product_variants': ('barcode',)},
    'order': {'order_items': ('sale_snapshot', 'customization')},
    'erp': {'erp_inventory_lots': ('warehouse_id', 'received_qty', 'source_lot_no')},
}
NEW_TABLES = {'catalog': (), 'order': ('shop_subscriptions', 'shop_subscription_invoices'),
              'erp': ('erp_lot_allocations',)}


def targets(selected):
    forbidden = ('DATABASE_URL', 'DATABASE_ADMIN_URL', 'AGENT_CONTROL_DATABASE_URL',
                 'AGENT_CONTROL_DATABASE_ADMIN_URL', 'SUPPORT_DATABASE_URL', 'SUPPORT_DATABASE_ADMIN_URL',
                 'CATALOG_DATABASE_URL', 'ORDER_DATABASE_URL', 'ERP_DATABASE_URL')
    if any(os.environ.get(key, '').strip() for key in forbidden):
        raise ValueError('only dedicated commerce admin URLs may be injected')
    if os.getenv('DB_ALLOW_SHARED_FALLBACK', 'false').lower() not in ('false', '0', 'no', 'off', ''):
        raise ValueError('shared database fallback must be disabled')
    configured = {domain: os.getenv(domain.upper() + '_DATABASE_ADMIN_URL', '').strip()
                  for domain in COLUMNS}
    identities = [_url_identity(url) for url in configured.values() if url]
    if len(identities) != len(set(identities)):
        raise ValueError('commerce databases must be physically distinct')
    result = []
    for domain in selected:
        if domain not in COLUMNS or not configured[domain]:
            raise ValueError('selected dedicated admin URL is required')
        _url_identity(configured[domain])
        result.append((domain, configured[domain]))
    return result


async def migrate(conn, domain, apply):
    if conn.dialect.name != 'postgresql':
        raise ValueError('PostgreSQL is required')
    changed = tuple(COLUMNS[domain]) + NEW_TABLES[domain]
    if not set(changed) <= set(tables_of(domain)):
        raise ValueError('release table ownership mismatch')
    issues = await verify_owner_policy_security(
        conn, domain, table_names=changed, allow_missing_tables=apply)
    if issues:
        raise ValueError('pre-mutation policy/runtime security failed: ' + '; '.join(issues))
    role = domain + '_runtime'
    safe_role = await conn.scalar(text('SELECT NOT rolsuper AND NOT rolbypassrls FROM pg_roles WHERE rolname=:role'), {'role':role})
    if safe_role is not True:
        raise ValueError('dedicated runtime role must exist without superuser or RLS bypass')
    await conn.execute(text("SELECT set_config('lock_timeout', '10s', true)"))
    await conn.execute(text("SELECT set_config('statement_timeout', '120s', true)"))
    await conn.execute(text("SELECT pg_advisory_xact_lock(74195, hashtext(:owner))"), {'owner':domain})
    existing = set(await conn.run_sync(lambda sync: inspect(sync).get_table_names()))
    if apply:
        for name, columns in COLUMNS[domain].items():
            if name not in existing:
                raise ValueError('base commerce schema must be deployed first: ' + name)
            current = {c['name'] for c in await conn.run_sync(lambda sync: inspect(sync).get_columns(name))}
            for key in columns:
                column = Base.metadata.tables[name].c[key]
                if column.server_default is None or column.nullable:
                    raise ValueError('additive column needs a deterministic non-null default')
                if key not in current:
                    definition = str(CreateColumn(column).compile(dialect=conn.dialect))
                    await conn.execute(text(f'ALTER TABLE "{name}" ADD COLUMN {definition}'))
        for name in NEW_TABLES[domain]:
            table = Base.metadata.tables[name]
            if name not in existing:
                await conn.execute(CreateTable(table))
                for index in table.indexes:
                    await conn.run_sync(lambda sync, idx=index: idx.create(sync))
        if NEW_TABLES[domain]:
            await apply_owner_scoped_rls(conn, NEW_TABLES[domain])
        for name in changed:
            await conn.execute(text(f'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE "{name}" TO "{role}"'))
    issues = []
    for name in changed:
        if not await conn.run_sync(lambda sync: inspect(sync).has_table(name)):
            issues.append(name + ': missing table');continue
        actual = {c['name']: c for c in await conn.run_sync(lambda sync: inspect(sync).get_columns(name))}
        required = COLUMNS[domain].get(name, tuple(Base.metadata.tables[name].c.keys()))
        for key in required:
            column = Base.metadata.tables[name].c[key]
            if key not in actual or actual[key]['nullable'] != column.nullable:
                issues.append(name + '.' + key + ': missing or wrong nullability')
            elif name in COLUMNS[domain] and actual[key].get('default') is None:
                issues.append(name + '.' + key + ': missing database default')
        if name in NEW_TABLES[domain]:
            expected = {tuple(c.name for c in constraint.columns) for constraint in Base.metadata.tables[name].constraints if constraint.__class__.__name__ == 'UniqueConstraint'}
            unique = {tuple(c['column_names']) for c in await conn.run_sync(lambda sync: inspect(sync).get_unique_constraints(name))}
            if not expected <= unique: issues.append(name + ': missing uniqueness constraint')
        if name in NEW_TABLES[domain]:
            expected_indexes = {tuple(c.name for c in index.columns) for index in Base.metadata.tables[name].indexes if index.unique}
            actual_indexes = {tuple(index['column_names']) for index in await conn.run_sync(lambda sync: inspect(sync).get_indexes(name)) if index['unique']}
            if not expected_indexes <= actual_indexes: issues.append(name + ': missing unique index')
        granted = await conn.scalar(text("SELECT bool_and(has_table_privilege(:role, :table, privilege)) FROM unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE']) AS privilege"), {'role':role,'table':name})
        if not granted: issues.append(name + ': missing runtime grant')
    issues.extend(await verify_owner_policy_security(conn, domain, table_names=changed))
    if issues:
        raise ValueError('; '.join(issues))
    return {'owner':domain,'tables':changed,'verified':True,'applied':apply}


async def run(command, selected):
    for domain, url in targets(selected):
        engine = create_async_engine(url, echo=False)
        try:
            async with engine.begin() as conn:
                if command == 'verify':
                    await conn.execute(text('SET TRANSACTION READ ONLY'))
                result = await migrate(conn, domain, command == 'apply-and-verify')
            print(json.dumps(result))
        finally:
            await engine.dispose()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['apply-and-verify','verify'])
    parser.add_argument('--target', choices=tuple(COLUMNS), action='append')
    args = parser.parse_args()
    try:
        asyncio.run(run(args.command, args.target or tuple(COLUMNS)))
    except Exception as exc:
        # DB driver errors can contain connection material: no raw exceptions.
        print('Product-type schema release blocked: ' + type(exc).__name__, file=sys.stderr)
        sys.exit(1)
