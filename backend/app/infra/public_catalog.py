"""Narrow, transaction-local SELECT scope for public marketplace discovery.

Only Catalog-owned public product data is included. This never grants service
context, changes tenant write policies, or reads Platform-owned tables.
"""
import json
from contextlib import asynccontextmanager

from fastapi import HTTPException
from sqlalchemy import inspect, text

PUBLIC_TABLES = {
    'products': 'active IS TRUE',
    'product_variants': 'active IS TRUE',
    'product_reviews': "status = 'published'",
}
POLICY = 'marketplace_public_read'


def apply_upgrade(bind):
    if bind.dialect.name != 'postgresql':
        return
    inspector = inspect(bind)
    for table, public_condition in PUBLIC_TABLES.items():
        if not inspector.has_table(table):
            continue
        bind.execute(text(f'DROP POLICY IF EXISTS {POLICY} ON {table}'))
        bind.execute(text(f"""
            CREATE POLICY {POLICY} ON {table} FOR SELECT USING (
                {public_condition} AND
                COALESCE(NULLIF(current_setting('app.public_seller_ids', true), ''), '[]')::jsonb ? tenant_id
            )
        """))


def apply_downgrade(bind):
    if bind.dialect.name != 'postgresql':
        return
    inspector = inspect(bind)
    for table in PUBLIC_TABLES:
        if inspector.has_table(table):
            bind.execute(text(f'DROP POLICY IF EXISTS {POLICY} ON {table}'))


def schema_issues(bind):
    if bind.dialect.name != 'postgresql':
        return []
    rows = bind.execute(text("""
        SELECT tablename FROM pg_policies
        WHERE schemaname = current_schema() AND policyname = :policy AND cmd = 'SELECT'
    """), {'policy': POLICY}).scalars().all()
    return [f'{table}.{POLICY} missing' for table in PUBLIC_TABLES if table not in rows]


@asynccontextmanager
async def public_catalog_scope(db, seller_ids):
    """IDs must come from the Platform-approved active seller registry."""
    postgres = db.get_bind().dialect.name == 'postgresql'
    previous = ''
    if postgres:
        connection = await db.connection()
        if await connection.run_sync(schema_issues):
            raise HTTPException(503, 'marketplace catalog migration required')
        previous = await db.scalar(text("SELECT current_setting('app.public_seller_ids', true)")) or ''
        await db.execute(text("SELECT set_config('app.public_seller_ids', :ids, true)"),
                         {'ids': json.dumps(sorted(set(seller_ids)))})
    try:
        yield
    except BaseException:
        if postgres:
            await db.rollback()
        raise
    else:
        if postgres:
            await db.execute(text("SELECT set_config('app.public_seller_ids', :ids, true)"),
                             {'ids': previous})
