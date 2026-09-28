"""Real PostgreSQL proof that cross-seller buyer review reads restore RLS."""
import os
import uuid

import pytest
from sqlalchemy import insert, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from MAPstore.backend.domain.catalog_models import ProductReview
from MAPstore.services.shop_catalog.api import _buyer_reviews


@pytest.mark.asyncio
async def test_buyer_review_select_is_user_filtered_and_restores_rls():
    url = os.getenv('COMMERCE_RECEIPT_TEST_URL')
    if not url:
        pytest.skip('requires isolated PostgreSQL')
    engine = create_async_engine(make_url(url).set(drivername='postgresql+asyncpg'))
    suffix = uuid.uuid4().hex
    schema, role = 'reviews_' + suffix, 'reader_' + suffix
    try:
        async with engine.connect() as conn:
            tx = await conn.begin()
            try:
                await conn.execute(text(f'CREATE SCHEMA {schema}'))
                await conn.execute(text(f'SET LOCAL search_path TO {schema}, public'))
                await conn.run_sync(ProductReview.__table__.create)
                await conn.execute(insert(ProductReview), [
                    dict(id=ident, tenant_id=seller, product_id='p', user_id=user,
                         order_id='o', order_item_id=ident, status='pending')
                    for ident, seller, user in [('mine-a', 'seller-a', 'buyer'),
                        ('mine-b', 'seller-b', 'buyer'), ('other', 'seller-a', 'other')]
                ])
                await conn.execute(text(f'CREATE ROLE {role} NOSUPERUSER NOBYPASSRLS'))
                await conn.execute(text(f'GRANT USAGE ON SCHEMA {schema} TO {role}'))
                await conn.execute(text(f'GRANT SELECT, INSERT ON product_reviews TO {role}'))
                await conn.execute(text('ALTER TABLE product_reviews ENABLE ROW LEVEL SECURITY'))
                await conn.execute(text('ALTER TABLE product_reviews FORCE ROW LEVEL SECURITY'))
                await conn.execute(text("""CREATE POLICY tenant_isolation ON product_reviews
                    USING (tenant_id=current_setting('app.tenant_id',true)
                           OR current_setting('app.is_service',true)='true')
                    WITH CHECK (tenant_id=current_setting('app.tenant_id',true)
                           OR current_setting('app.is_service',true)='true')"""))
                await conn.execute(text(f'SET LOCAL ROLE {role}'))
                await conn.execute(text("SELECT set_config('app.tenant_id','buyer',true)"))
                await conn.execute(text("SELECT set_config('app.is_service','false',true)"))
                session = AsyncSession(bind=conn)
                assert set(r.id for r in await _buyer_reviews(session, 'buyer')) == {'mine-a','mine-b'}
                assert await conn.scalar(text("SELECT current_setting('app.is_service')")) == 'false'
                assert (await conn.scalars(select(ProductReview.id))).all() == []
                async with conn.begin_nested() as savepoint:
                    with pytest.raises(Exception, match='row-level security'):
                        await conn.execute(insert(ProductReview).values(id='injected',
                            tenant_id='seller-a', product_id='p', user_id='buyer',
                            order_id='o', order_item_id='injected'))
                    await savepoint.rollback()
            finally:
                await tx.rollback()
    finally:
        await engine.dispose()
