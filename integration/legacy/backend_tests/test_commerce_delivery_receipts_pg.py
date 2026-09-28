"""Execute receipt reads against disposable, real PostgreSQL owner databases.

Set COMMERCE_RECEIPT_TEST_URL to a disposable PostgreSQL server's postgres DB.
The two shop_* databases must not already exist; existing data is never dropped.
"""
import json
import os

import asyncpg
import pytest

from backend.scripts.commerce_delivery_receipts import read_receipts, verify_receipts
from test_commerce_delivery_receipts import example


@pytest.mark.asyncio
async def test_receipt_queries_on_postgresql(monkeypatch):
    url = os.getenv('COMMERCE_RECEIPT_TEST_URL')
    if not url:
        pytest.skip('disposable PostgreSQL URL is not configured')
    from sqlalchemy.engine import make_url
    parsed = make_url(url)
    assert parsed.database == 'postgres'
    maintenance = await asyncpg.connect(url)
    created = []
    facts, records = example()
    try:
        for owner in ('order', 'erp'):
            name = f'shop_{owner}'
            assert not await maintenance.fetchval('SELECT 1 FROM pg_database WHERE datname=$1', name)
            await maintenance.execute(f'CREATE DATABASE {name}')
            created.append(name)
            owner_url = parsed.set(database=name)
            monkeypatch.setenv(f'{owner.upper()}_DATABASE_ADMIN_URL',
                               owner_url.set(drivername='postgresql+asyncpg').render_as_string(hide_password=False))
            conn = await asyncpg.connect(owner_url.render_as_string(hide_password=False))
            try:
                groups = {'order': 'orders', 'webhooks': 'processed_webhook_events',
                          'refunds': 'payment_refund_receipts'} if owner == 'order' else {
                              'bookings': 'erp_yunexpress_booking_receipts'}
                for group, table in groups.items():
                    rows = [dict(row) for row in records[group]]
                    if group == 'order':
                        for row in rows:
                            row['address'] = json.dumps({'country': row.pop('country')})
                    else:
                        for row in rows:
                            row['provider'] = {'bookings': 'yunexpress', 'webhooks': 'stripe_shop',
                                               'refunds': 'stripe'}[group]
                    fields = list(rows[0])
                    types = {key: ('jsonb' if key == 'address' else
                                    'integer' if isinstance(rows[0][key], int) else 'text') for key in fields}
                    definitions = ','.join(f'{key} {types[key]}' for key in fields)
                    await conn.execute(f'CREATE TABLE {table} ({definitions})')
                    parameters = ','.join(f'${i+1}' for i in range(len(fields)))
                    for row in rows:
                        await conn.execute(f'INSERT INTO {table} ({",".join(fields)}) VALUES ({parameters})',
                                           *[row[key] for key in fields])
            finally:
                await conn.close()
        loaded = await read_receipts(facts['order_id'])
        verify_receipts(facts, loaded)
        assert (await read_receipts('absent'))['order'] == []
    finally:
        for name in reversed(created):
            await maintenance.execute(f'DROP DATABASE {name}')
        await maintenance.close()
