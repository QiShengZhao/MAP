"""Concurrent Catalog reservations against an isolated PostgreSQL schema."""
import asyncio
import os
import uuid

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from MAPstore.backend.domain.catalog_models import Product, ProductVariant, StockAdjustmentIdempotency
from MAPstore.services.shop_catalog.internal_api import StockAdjustIn, stock_adjust


async def test_concurrent_reserve_fulfill_and_idempotency():
    url = os.getenv('COMMERCE_RECEIPT_TEST_URL')
    if not url:
        pytest.skip('requires isolated PostgreSQL')
    schema = 'sku_' + uuid.uuid4().hex
    admin = create_async_engine(url)
    async with admin.begin() as connection:
        await connection.execute(text(f'CREATE SCHEMA {schema}'))
    engine = create_async_engine(url, connect_args={'server_settings': {'search_path': schema + ',public'}})
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as connection:
            for model in (Product, ProductVariant, StockAdjustmentIdempotency):
                await connection.run_sync(model.__table__.create)
        async with sessions() as session:
            product = Product(tenant_id='merchant', name='Concurrency fixture', stock=0)
            session.add(product); await session.flush()
            variant = ProductVariant(tenant_id='merchant', product_id=product.id, sku='PG-SKU', stock=5)
            session.add(variant); await session.commit()
            pid, vid = product.id, variant.id
        line = {'product_id': pid, 'variant_id': vid, 'qty': 1}
        async def reserve(key):
            async with sessions() as session:
                return await stock_adjust(StockAdjustIn(tenant_id='merchant', lines=[line], idempotency_key=key), session)
        results = await asyncio.gather(*(reserve(f'buyer-{i}') for i in range(20)))
        assert sum(bool(x['ok']) for x in results) == 5
        async with sessions() as session:
            row = await session.get(ProductVariant, vid)
            assert (row.stock, row.reserved_stock) == (0, 5)
            # All five fulfilled units were already removed from sellable stock.
            result = await stock_adjust(StockAdjustIn(tenant_id='merchant', lines=[{**line, 'qty':5}],
                fulfill_reserved=True, idempotency_key='fulfill-all'), session)
            assert result['ok'] is True
            await session.refresh(row)
            assert (row.stock, row.reserved_stock) == (0, 0)
            row.stock = 5; await session.commit()
        results = await asyncio.gather(*(reserve('retry-same-order') for _ in range(12)))
        assert all(x['ok'] for x in results)
        async with sessions() as session:
            row = await session.get(ProductVariant, vid)
            assert (row.stock, row.reserved_stock) == (4, 1)
            result = await stock_adjust(StockAdjustIn(tenant_id='merchant', lines=[line], release=True,
                idempotency_key='cancel-once'), session)
            assert result['ok'] is True
            await session.refresh(row)
            assert (row.stock, row.reserved_stock) == (5, 0)
        async with sessions() as session:
            preorder = Product(tenant_id='merchant', name='Preorder concurrency fixture', stock=0,
                               sale_policy={'kind':'preorder','preorder_capacity':3})
            session.add(preorder);await session.commit();preorder_id = preorder.id
        async def reserve_preorder(key):
            async with sessions() as session:
                return await stock_adjust(StockAdjustIn(tenant_id='merchant',
                    lines=[{'product_id':preorder_id,'qty':1}], idempotency_key=key),session)
        results = await asyncio.gather(*(reserve_preorder(f'preorder-{i}') for i in range(20)))
        assert sum(bool(x['ok']) for x in results) == 3
        async with sessions() as session:
            row = await session.get(Product,preorder_id)
            assert (row.stock,row.reserved_stock,row.preorder_reserved) == (0,0,3)
            receipt = StockAdjustIn(tenant_id='merchant',lines=[{'product_id':preorder_id,'qty':3}],
                inventory_delta=True,release=True,idempotency_key='preorder-inbound')
            assert (await stock_adjust(receipt,session))['ok']
            assert (await stock_adjust(receipt,session))['ok']
            await session.refresh(row)
            assert (row.stock,row.preorder_reserved) == (3,3)
            shipment = StockAdjustIn(tenant_id='merchant',lines=[{'product_id':preorder_id,'qty':2}],
                fulfill_reserved=True,idempotency_key='preorder-shipment')
            assert (await stock_adjust(shipment,session))['ok']
            assert (await stock_adjust(shipment,session))['ok']
            await session.refresh(row)
            assert (row.stock,row.reserved_stock,row.preorder_reserved) == (1,0,3)
    finally:
        await engine.dispose()
        async with admin.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA {schema} CASCADE'))
        await admin.dispose()
