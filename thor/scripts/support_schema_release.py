"""Release only the dedicated Support database; never run the whole migration chain."""
import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from MAPstore.services.shop_support.schema import upgrade_support_schema, verify_support_schema


async def run(apply=False):
    url = os.environ.get('SUPPORT_DATABASE_ADMIN_URL', '')
    if not url or any(os.environ.get(k) for k in ('DATABASE_URL','PLATFORM_DATABASE_URL','AGENT_DATABASE_URL','ORDER_DATABASE_ADMIN_URL','CATALOG_DATABASE_ADMIN_URL','ERP_DATABASE_ADMIN_URL')):
        raise ValueError('only a dedicated SUPPORT_DATABASE_ADMIN_URL may be injected')
    parsed = make_url(url)
    if parsed.get_backend_name() != 'postgresql' or not parsed.database or 'support' not in parsed.database.lower():
        raise ValueError('dedicated Support PostgreSQL database required')
    engine = create_async_engine(url)
    try:
        async with engine.begin() as conn:
            await conn.execute(text("SET LOCAL lock_timeout='10s'"))
            await conn.execute(text("SET LOCAL statement_timeout='120s'"))
            await conn.execute(text('SELECT pg_advisory_xact_lock(74196)'))
            safe = await conn.scalar(text("SELECT NOT rolsuper AND NOT rolbypassrls FROM pg_roles WHERE rolname='support_runtime'"))
            if safe is not True:
                raise ValueError('safe support_runtime role required')
            if apply:
                await conn.run_sync(upgrade_support_schema)
            result = await conn.run_sync(verify_support_schema)
            result['unrouted_order_tickets'] = await conn.scalar(text("SELECT count(*) FROM support_tickets WHERE order_id IS NOT NULL AND seller_tenant_id=''"))
            if result['unrouted_order_tickets']:
                raise ValueError('verified Order-owner backfill required before enabling merchant conversations')
            print(json.dumps(result))
    finally:
        await engine.dispose()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=['apply-and-verify','verify'])
    asyncio.run(run(parser.parse_args().mode == 'apply-and-verify'))
