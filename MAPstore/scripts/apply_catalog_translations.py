"""Apply reviewed text only to the Catalog database; dry-run unless --apply.

Run inside shop-catalog with PYTHONPATH=/app/backend:/app. Backups contain only
product identity and before/after translation dictionaries, never credentials.
A restore refuses to overwrite translations changed since this operation.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path

from sqlalchemy import select

from MAPstore.core.database import session_maker, set_tenant_context
from MAPstore.core.db_bindings import CATALOG
from MAPstore.backend.domain.catalog_models import Product


def plan_product(product, row, tenant_id, locales):
    if product.tenant_id != tenant_id or product.id != row['id'] or product.slug != row['slug']:
        raise ValueError('Product identity or tenant mismatch')
    source = hashlib.sha256((product.name + '\0' + (product.description or '')).encode()).hexdigest()
    if source != row['source_sha256']:
        raise ValueError(f'Source changed: {product.id}; review translations again')
    before, after = {}, {}
    for field in ('names', 'descriptions'):
        proposed = row[field]
        if set(proposed) != set(locales) or not all(isinstance(v, str) and v.strip() for v in proposed.values()):
            raise ValueError(f'Incomplete translations: {product.id}')
        current = getattr(product, field) or {}
        if not isinstance(current, dict):
            raise ValueError('Invalid stored translation dictionary')
        before[field] = dict(current)
        # Existing reviewed translations always win; blanks can be repaired.
        after[field] = {**proposed, **{k: v for k, v in current.items() if v}}
    return {'id': product.id, 'slug': product.slug, 'before': before, 'after': after}


def write_backup(path, data):
    # Never overwrite a previous backup. Persist before committing changes.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as out:
        json.dump(data, out, ensure_ascii=False, indent=2)
        out.flush()
        os.fsync(out.fileno())


async def run(args):
    data = json.loads(Path(args.manifest).read_text(encoding='utf-8'))
    tenant_id, rows = data['tenant_id'], data['products']
    ids = [row['id'] for row in rows]
    if not tenant_id or not rows or len(set(ids)) != len(ids):
        raise ValueError('Empty scope or duplicate product IDs')
    async with session_maker(CATALOG)() as db:
        async with db.begin():
            await set_tenant_context(db, tenant_id)
            query = select(Product).where(Product.tenant_id == tenant_id, Product.id.in_(ids))
            if args.apply:
                query = query.with_for_update()
            products = {p.id: p for p in (await db.scalars(query)).all()}
            if set(products) != set(ids):
                raise ValueError('Missing products within the specified tenant; no changes applied')
            plans = []
            for row in rows:
                p = products[row['id']]
                if args.restore:
                    if p.slug != row['slug'] or any((getattr(p, f) or {}) != row['after'][f] for f in ('names', 'descriptions')):
                        raise ValueError('Translations changed after backup; refusing restore')
                    plans.append({**row, 'before': row['after'], 'after': row['before']})
                else:
                    plans.append(plan_product(p, row, tenant_id, data['locales']))
            changed = [p for p in plans if p['before'] != p['after']]
            if args.apply and changed:
                if not args.backup:
                    raise ValueError('--backup is required to apply or restore')
                write_backup(args.backup, {'version': 1, 'tenant_id': tenant_id, 'products': plans})
                for row in changed:
                    p = products[row['id']]
                    p.names = row['after']['names']
                    p.descriptions = row['after']['descriptions']
            print(json.dumps({'mode': 'apply' if args.apply else 'dry-run', 'restore': args.restore,
                              'scoped_products': len(plans), 'changed_products': len(changed)}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', required=True)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--backup')
    parser.add_argument('--restore', action='store_true', help='Use a prior backup as manifest; exact after-state guard')
    asyncio.run(run(parser.parse_args()))
