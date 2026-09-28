"""Global discovery ordering, currency boundaries and seller provenance."""
from datetime import datetime

from thor.domain.models import Tenant, SellerShop
from MAPstore.backend.domain.catalog_models import Product, ProductVariant, ProductReview


async def _seed(db):
    products = {}
    for slug, status, price, currency, active in [
        ('alpha', 'active', 5000, 'USD', True),
        ('beta', 'active', 2000, 'USD', True),
        ('closed', 'suspended', 1, 'USD', True),
        ('pending', 'pending', 1, 'USD', True),
        ('hidden', 'active', 1, 'USD', False),
        ('euro', 'active', 100, 'EUR', True),
    ]:
        tenant = Tenant(name=slug, slug=slug)
        db.add(tenant)
        await db.flush()
        db.add(SellerShop(tenant_id=tenant.id, store_name=slug.title(),
                          store_slug=slug, status=status))
        product = Product(tenant_id=tenant.id, name=f'{slug} Keyboard', slug='keyboard',
                          price_cents=price, currency=currency, stock=10, active=active,
                          created_at=datetime(2025, 1, 1))
        db.add(product)
        await db.flush()
        products[slug] = product
    # Alpha's card displays the cheaper active variant; the base price is higher.
    alpha = products['alpha']
    db.add(ProductVariant(tenant_id=alpha.tenant_id, product_id=alpha.id,
                          sku='alpha-low', price_cents=1000, stock=3))
    db.add(ProductVariant(tenant_id=alpha.tenant_id, product_id=alpha.id,
                          sku='alpha-hidden', price_cents=1, stock=3, active=False))
    beta = products['beta']
    db.add(ProductReview(tenant_id=beta.tenant_id, product_id=beta.id, rating=5,
                         user_id='buyer', order_id='order', order_item_id='item', status='published'))
    await db.commit()
    return products


async def test_global_search_price_pagination_and_identity(client, db_session, monkeypatch):
    from MAPstore.services.shop_catalog import search
    async def forbidden_facets(*args, **kwargs):
        raise AssertionError("global discovery must not load every match for unused facets")
    monkeypatch.setattr(search, "compute_facets", forbidden_facets)
    products = await _seed(db_session)
    seen = []
    for page in [1, 2]:
        response = await client.get('/v1/shop/marketplace/products', params={
            'q': 'Keyboard', 'sort': 'price_asc', 'page': page, 'page_size': 1})
        assert response.status_code == 200, response.text
        body = response.json()
        assert body['total'] == 2
        assert body['currencies'] == ['EUR', 'USD']
        p = body['products'][0]
        seen.append(p['id'])
        assert p['seller']['store_slug'] in ('alpha', 'beta')
        assert p['seller']['tenant_id'] == products[p['seller']['store_slug']].tenant_id
        assert set(p['seller']) == {'tenant_id', 'store_slug', 'store_name'}
        assert p['slug'] == 'keyboard'  # same slug across shops stays unambiguous
        if page == 1:
            assert p['price_cents'] == 1000
    assert seen == [products['alpha'].id, products['beta'].id]
    response = await client.get('/v1/shop/marketplace/products', params={'currency': 'EUR'})
    assert [p['id'] for p in response.json()['products']] == [products['euro'].id]
    response = await client.get('/v1/shop/marketplace/products', params={'currency': 'JPY'})
    assert response.json()['products'] == []
    assert response.json()['total'] == 0


async def test_global_rating_and_suspension_are_not_cached(client, db_session):
    from sqlalchemy import select
    products = await _seed(db_session)
    response = await client.get('/v1/shop/marketplace/products', params={'sort': 'rating', 'page_size': 1})
    assert response.status_code == 200, response.text
    assert response.json()['products'][0]['id'] == products['beta'].id
    shop = await db_session.scalar(select(SellerShop).where(SellerShop.store_slug == 'beta'))
    shop.status = 'suspended'
    await db_session.commit()
    response = await client.get('/v1/shop/marketplace/products', params={'sort': 'rating', 'page_size': 1})
    assert response.json()['total'] == 1
    assert response.json()['products'][0]['id'] == products['alpha'].id


async def test_marketplace_request_bounds(client):
    for params in ({'currency': 'usd'}, {'page': 0}, {'page_size': 49}, {'sort': 'random'}, {'q': 'x' * 129}):
        response = await client.get('/v1/shop/marketplace/products', params=params)
        assert response.status_code == 422


async def test_price_range_uses_card_price_before_total_suggestions_and_pages(client, db_session):
    products = await _seed(db_session)
    # Alpha's visible card price is its active SKU (1000), not its SPU (5000).
    response = await client.get('/v1/shop/marketplace/products', params={
        'min_price_cents': 1500, 'max_price_cents': 2500, 'page_size': 1,
    })
    assert response.status_code == 200, response.text
    assert response.json()['total'] == 1
    assert [item['id'] for item in response.json()['products']] == [products['beta'].id]
    suggestion = await client.get('/v1/shop/marketplace/products', params={
        'q': 'Keybord', 'min_price_cents': 1500, 'max_price_cents': 2500,
    })
    assert suggestion.status_code == 200, suggestion.text
    assert suggestion.json()['total'] == 0
    assert [item['id'] for item in suggestion.json()['suggestions']] == [products['beta'].id]
    invalid = await client.get('/v1/shop/marketplace/products', params={
        'min_price_cents': 2500, 'max_price_cents': 1500,
    })
    assert invalid.status_code == 422


async def test_stock_filter_uses_exact_active_skus_before_pagination(client, db_session):
    from sqlalchemy import select
    products = await _seed(db_session)
    alpha = products['alpha']
    alpha.stock = 100  # Must not rescue an out-of-stock active SKU.
    variant = await db_session.scalar(select(ProductVariant).where(
        ProductVariant.product_id == alpha.id, ProductVariant.active.is_(True)))
    variant.stock = 0
    await db_session.commit()
    response = await client.get('/v1/shop/marketplace/products', params={
        'in_stock': 'true', 'page_size': 1, 'sort': 'price_asc'})
    assert response.status_code == 200, response.text
    assert response.json()['total'] == 1
    assert [p['id'] for p in response.json()['products']] == [products['beta'].id]
    variant.stock = 2
    await db_session.commit()
    response = await client.get('/v1/shop/marketplace/products', params={
        'in_stock': 'true', 'page_size': 1, 'page': 2, 'sort': 'price_asc'})
    assert response.json()['total'] == 2
    assert [p['id'] for p in response.json()['products']] == [products['beta'].id]
    products['beta'].stock = 0
    await db_session.commit()
    response = await client.get('/v1/shop/marketplace/products', params={
        'in_stock': 'true', 'min_rating': 4})
    assert response.json()['total'] == 0
    assert response.json()['products'] == []


async def test_rating_filter_uses_published_owned_reviews_and_filters_suggestions(client, db_session):
    products = await _seed(db_session)
    alpha, beta = products['alpha'], products['beta']
    db_session.add(ProductReview(tenant_id=beta.tenant_id, product_id=alpha.id,
        rating=5, user_id='wrong-owner', order_id='o2', order_item_id='i2', status='published'))
    db_session.add(ProductReview(tenant_id=beta.tenant_id, product_id=beta.id,
        rating=1, user_id='unpublished', order_id='o3', order_item_id='i3', status='pending'))
    await db_session.commit()
    for sort in ['new', 'rating', 'price_asc', 'price_desc']:
        response = await client.get('/v1/shop/marketplace/products', params={
            'min_rating': 4, 'sort': sort, 'page_size': 1})
        assert response.status_code == 200, response.text
        assert response.json()['total'] == 1
        assert [p['id'] for p in response.json()['products']] == [beta.id]
    suggestion = await client.get('/v1/shop/marketplace/products', params={
        'q': 'Keybord', 'min_rating': 4, 'in_stock': 'true'})
    assert suggestion.status_code == 200, suggestion.text
    assert suggestion.json()['total'] == 0
    assert [p['id'] for p in suggestion.json()['suggestions']] == [beta.id]
    db_session.add(ProductReview(tenant_id=beta.tenant_id, product_id=beta.id,
        rating=2, user_id='published', order_id='o4', order_item_id='i4', status='published'))
    await db_session.commit()
    response = await client.get('/v1/shop/marketplace/products', params={'min_rating': 4})
    assert response.json()['total'] == 0  # Actual mean 3.5, not a rounded 4.
    for value in ['0', '6', '3.5', 'bad']:
        response = await client.get('/v1/shop/marketplace/products', params={'min_rating': value})
        assert response.status_code == 422


async def test_localized_search_keeps_global_filters_and_returns_selected_language(client, db_session):
    products = await _seed(db_session)
    for key, p in products.items():
        p.names = {'zh-CN': f'{key} 中文键盘', 'ja': f'{key} キーボード'}
        p.descriptions = {'zh-CN': '办公用品', 'ja': '仕事用品'}
    await db_session.commit()
    response = await client.get('/v1/shop/marketplace/products', params={'q': '键盘', 'lang': 'zh-CN'})
    assert response.status_code == 200, response.text
    assert {p['id'] for p in response.json()['products']} == {products['alpha'].id, products['beta'].id}
    assert all('中文键盘' in p['name'] for p in response.json()['products'])
    response = await client.get('/v1/shop/marketplace/products', params={'q': '办公', 'lang': 'zh-CN', 'currency': 'EUR'})
    assert [p['id'] for p in response.json()['products']] == [products['euro'].id]
    response = await client.get('/v1/shop/marketplace/products', params={'q': 'キーボード', 'lang': 'ja', 'min_rating': 4})
    assert [p['id'] for p in response.json()['products']] == [products['beta'].id]
