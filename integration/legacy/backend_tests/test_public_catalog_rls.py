"""Real PostgreSQL proof that public catalog context grants SELECT only."""
import os
import uuid

import pytest
from sqlalchemy import create_engine, text

from integration.commerce.public_catalog import apply_upgrade, apply_downgrade, schema_issues


def test_public_catalog_policies_with_unprivileged_role():
    url = os.environ.get('CATALOG_SEARCH_TEST_URL')
    if not url:
        pytest.skip('requires isolated PostgreSQL database')
    engine = create_engine(url)
    suffix = uuid.uuid4().hex
    schema, role = 'catalog_' + suffix, 'reader_' + suffix
    try:
        with engine.connect() as conn:
            tx = conn.begin()
            try:
                conn.execute(text(f'CREATE SCHEMA {schema}'))
                conn.execute(text(f'SET LOCAL search_path TO {schema}, public'))
                conn.execute(text(f'CREATE ROLE {role} NOSUPERUSER NOBYPASSRLS'))
                conn.execute(text(f'GRANT USAGE ON SCHEMA {schema} TO {role}'))
                for table, extra in [('products', 'active boolean'),
                                     ('product_variants', 'active boolean'),
                                     ('product_reviews', 'status text')]:
                    conn.execute(text(f'CREATE TABLE {table} (id text, tenant_id text, {extra})'))
                    conn.execute(text(f'ALTER TABLE {table} ENABLE ROW LEVEL SECURITY'))
                    conn.execute(text(f'ALTER TABLE {table} FORCE ROW LEVEL SECURITY'))
                    conn.execute(text(f"CREATE POLICY tenant_isolation ON {table} USING (tenant_id = current_setting('app.tenant_id', true))"))
                    conn.execute(text(f'GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO {role}'))
                conn.execute(text("INSERT INTO products VALUES ('visible','approved',true), ('hidden','approved',false), ('other','excluded',true)"))
                conn.execute(text("INSERT INTO product_variants VALUES ('visible','approved',true), ('hidden','approved',false), ('other','excluded',true)"))
                conn.execute(text("INSERT INTO product_reviews VALUES ('visible','approved','published'), ('hidden','approved','pending'), ('other','excluded','published')"))
                assert len(schema_issues(conn)) == 3
                apply_upgrade(conn)
                apply_upgrade(conn)
                assert schema_issues(conn) == []
                conn.execute(text(f'SET LOCAL ROLE {role}'))
                conn.execute(text("SELECT set_config('app.tenant_id', '', true)"))
                for table in ('products', 'product_variants', 'product_reviews'):
                    assert conn.scalar(text(f'SELECT count(*) FROM {table}')) == 0
                conn.execute(text("SELECT set_config('app.public_seller_ids', '[\"approved\"]', true)"))
                for table in ('products', 'product_variants', 'product_reviews'):
                    assert conn.execute(text(f'SELECT id FROM {table}')).scalars().all() == ['visible']
                    assert conn.execute(text(f"DELETE FROM {table} WHERE id='visible'")).rowcount == 0
                    assert conn.execute(text(f"UPDATE {table} SET tenant_id='stolen' WHERE id='visible'")).rowcount == 0
                with conn.begin_nested() as savepoint:
                    with pytest.raises(Exception, match='row-level security'):
                        conn.execute(text("INSERT INTO products VALUES ('injected','approved',true)"))
                    savepoint.rollback()
                conn.execute(text("SELECT set_config('app.public_seller_ids', '[]', true)"))
                assert conn.scalar(text('SELECT count(*) FROM products')) == 0
                conn.execute(text('RESET ROLE'))
                apply_downgrade(conn)
                assert len(schema_issues(conn)) == 3
            finally:
                tx.rollback()
    finally:
        engine.dispose()


async def test_marketplace_query_with_asyncpg_and_context_cleanup(monkeypatch):
    url = os.environ.get('CATALOG_SEARCH_TEST_URL')
    if not url:
        pytest.skip('requires isolated PostgreSQL database')
    from sqlalchemy.engine import make_url
    from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
    from sqlalchemy.schema import CreateTable
    from integration.commerce.catalog_search_schema import apply_upgrade as search_upgrade
    from MAPstore.backend.domain.catalog_models import Product, ProductVariant, ProductReview
    from MAPstore.services.shop_catalog import api
    engine = create_async_engine(make_url(url).set(drivername='postgresql+asyncpg'))
    suffix = uuid.uuid4().hex
    schema, role = 'catalog_' + suffix, 'reader_' + suffix
    async def active_shops(db):
        return [dict(tenant_id='approved', store_slug='approved', store_name='Approved', status='active')]
    monkeypatch.setattr(api.platform_client, 'list_active_seller_shops', active_shops)
    try:
        async with engine.connect() as conn:
            tx = await conn.begin()
            try:
                await conn.execute(text(f'CREATE SCHEMA {schema}'))
                await conn.execute(text(f'SET LOCAL search_path TO {schema}, public'))
                await conn.execute(text(f'CREATE ROLE {role} NOSUPERUSER NOBYPASSRLS'))
                await conn.execute(text(f'GRANT USAGE ON SCHEMA {schema} TO {role}'))
                for model in (Product, ProductVariant, ProductReview):
                    await conn.execute(CreateTable(model.__table__, include_foreign_key_constraints=[]))
                    table = model.__tablename__
                    await conn.execute(text(f'ALTER TABLE {table} ENABLE ROW LEVEL SECURITY'))
                    await conn.execute(text(f'ALTER TABLE {table} FORCE ROW LEVEL SECURITY'))
                    await conn.execute(text(f'GRANT SELECT ON {table} TO {role}'))
                await conn.run_sync(search_upgrade)
                await conn.run_sync(apply_upgrade)
                async with AsyncSession(bind=conn, expire_on_commit=False) as db:
                    product = Product(tenant_id='approved', name='Keyboard', price_cents=3000, stock=1)
                    hidden = Product(tenant_id='excluded', name='Keyboard', price_cents=1, stock=1)
                    db.add_all([product, hidden])
                    await db.flush()
                    db.add(ProductVariant(tenant_id='approved', product_id=product.id, sku='keyboard', price_cents=1000, stock=1))
                    await db.flush()
                    await db.execute(text(f'SET LOCAL ROLE {role}'))
                    kwargs = dict(q='keyboard', sort='price_asc', currency='USD', category=None,
                                  page=1, page_size=24, on_sale=False, in_stock=False, min_rating=None, lang='en', request=None, db=db)
                    result = await api.marketplace_products(**kwargs)
                    assert result['total'] == 1
                    assert result['products'][0]['price_cents'] == 1000
                    assert result['products'][0]['seller']['store_slug'] == 'approved'
                    filtered = await api.marketplace_products(**{**kwargs, 'in_stock': True})
                    assert filtered['total'] == 1
                    unrated = await api.marketplace_products(**{**kwargs, 'in_stock': True, 'min_rating': 4})
                    assert unrated['total'] == 0
                    # The same connection loses public read access after the scope exits.
                    assert await db.scalar(text('SELECT count(*) FROM products')) == 0
                    await db.execute(text('RESET ROLE'))
                    await conn.run_sync(apply_downgrade)
                    await db.execute(text(f'SET LOCAL ROLE {role}'))
                    from fastapi import HTTPException
                    with pytest.raises(HTTPException) as failure:
                        await api.marketplace_products(**kwargs)
                    assert failure.value.status_code == 503
            finally:
                if tx.is_active:
                    await tx.rollback()
    finally:
        await engine.dispose()
