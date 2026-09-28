"""Search schema must also exist after owner-scoped Catalog bootstrap.

Set CATALOG_SEARCH_TEST_URL to an isolated PostgreSQL test database. Each test
uses a transaction-local private schema and rolls back all DDL and test data.
"""
import os
import uuid

import pytest
from sqlalchemy import create_engine, inspect, text

from integration.commerce.catalog_search_schema import apply_upgrade, apply_downgrade, search_schema_issues


def test_search_schema_sqlite_is_unchanged():
    engine = create_engine('sqlite://')
    with engine.begin() as conn:
        conn.execute(text('CREATE TABLE products (name text, description text, tags text)'))
        apply_upgrade(conn)
        assert {c['name'] for c in inspect(conn).get_columns('products')} == {
            'name', 'description', 'tags'}
    engine.dispose()


def test_search_schema_postgres_roundtrip():
    url = os.environ.get('CATALOG_SEARCH_TEST_URL')
    if not url:
        pytest.skip('requires isolated CATALOG_SEARCH_TEST_URL')
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            transaction = conn.begin()
            try:
                schema = 'search_test_' + uuid.uuid4().hex
                conn.execute(text(f'CREATE SCHEMA {schema}'))
                conn.execute(text(f'SET LOCAL search_path TO {schema}, public'))
                conn.execute(text('CREATE TABLE products (name text, description text, tags json)'))
                conn.execute(text("INSERT INTO products VALUES ('Wireless Keyboard', '无线键盘', '[\"electronics\"]')"))
                assert search_schema_issues(conn)
                apply_upgrade(conn)
                apply_upgrade(conn)
                assert search_schema_issues(conn) == []
                indexes = {i['name'] for i in inspect(conn).get_indexes('products')}
                assert {'ix_products_name_trgm', 'ix_products_description_trgm',
                        'ix_products_search_vector'} <= indexes
                from sqlalchemy import select
                from MAPstore.backend.domain.catalog_models import Product
                from MAPstore.services.shop_catalog.search import _tsvector_clause, _trgm_hit_clause
                for clause in (_tsvector_clause(['keyboard']), _trgm_hit_clause(['无线'])):
                    query = select(Product.name).where(clause)
                    assert conn.scalar(query) == 'Wireless Keyboard'
                conn.execute(text("UPDATE products SET name = 'Wireless Mouse'"))
                assert conn.scalar(text("SELECT count(*) FROM products WHERE search_vector @@ plainto_tsquery('simple', 'mouse')")) == 1
                assert conn.scalar(text("SELECT count(*) FROM products WHERE search_vector @@ plainto_tsquery('simple', 'keyboard')")) == 0
                apply_downgrade(conn)
                apply_downgrade(conn)
                assert 'search_vector' not in {c['name'] for c in inspect(conn).get_columns('products')}
            finally:
                transaction.rollback()
    finally:
        engine.dispose()


async def test_search_queries_with_runtime_asyncpg_driver():
    url = os.environ.get('CATALOG_SEARCH_TEST_URL')
    if not url:
        pytest.skip('requires isolated CATALOG_SEARCH_TEST_URL')
    from sqlalchemy import select
    from sqlalchemy.engine import make_url
    from sqlalchemy.ext.asyncio import create_async_engine
    from MAPstore.backend.domain.catalog_models import Product
    from MAPstore.services.shop_catalog.search import _tsvector_clause, _trgm_hit_clause
    engine = create_async_engine(make_url(url).set(drivername='postgresql+asyncpg'))
    try:
        async with engine.connect() as conn:
            transaction = await conn.begin()
            try:
                schema = 'search_test_' + uuid.uuid4().hex
                await conn.execute(text(f'CREATE SCHEMA {schema}'))
                await conn.execute(text(f'SET LOCAL search_path TO {schema}, public'))
                await conn.execute(text('CREATE TABLE products (name text, description text, tags json)'))
                await conn.execute(text("INSERT INTO products VALUES ('Keyboard', '无线键盘', '[]')"))
                await conn.run_sync(apply_upgrade)
                for clause in (_tsvector_clause(['keyboard']), _trgm_hit_clause(['无线'])):
                    assert await conn.scalar(select(Product.name).where(clause)) == 'Keyboard'
            finally:
                await transaction.rollback()
    finally:
        await engine.dispose()
