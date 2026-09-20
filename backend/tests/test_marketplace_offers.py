from sqlalchemy import select
from thor.domain.models import SellerShop
from MAPstore.backend.domain.catalog_models import ProductVariant
from test_shop_marketplace import _seed
from test_shop_catalog import _make_admin, _register


async def setup(client, db):
    products = await _seed(db)
    admin = await _make_admin(client, db)
    result = await client.post('/v1/shop/marketplace/admin/products', headers=admin,
        json={'title':'Exact keyboard', 'brand':'Example', 'model':'K1', 'specification':'US layout, black, single unit'})
    assert result.status_code == 200, result.text
    master = result.json()['id']
    variant = await db.scalar(select(ProductVariant).where(ProductVariant.sku == 'alpha-low'))
    return products, admin, master, variant


async def test_curated_offers_live_prices_and_identity_invalidation(client, db_session):
    products, admin, master, variant = await setup(client, db_session)
    for slug, variant_id in [('alpha',variant.id),('beta','')]:
        snapshot = (await client.get('/v1/shop/marketplace/admin/source',headers=admin,params={'shop':slug,'product_id':products[slug].id,'variant_id':variant_id})).json()
        r = await client.post('/v1/shop/marketplace/admin/offers', headers=admin, json={
            'catalog_product_id': master, 'shop': slug,
            'product_id': products[slug].id, 'variant_id':variant_id, 'identity_hash':snapshot['identity_hash'],
            'reason': 'initial catalog review'})
        assert r.status_code == 200, r.text
    url = f"/v1/shop/marketplace/product-offers/{products['alpha'].id}"
    params = {'shop':'alpha', 'variant_id':variant.id}
    r = await client.get(url, params=params)
    assert r.status_code == 200, r.text
    assert [o['shop'] for o in r.json()['offers']] == ['alpha','beta']
    assert r.json()['offers'][0]['variant_id'] == variant.id
    for offer in r.json()['offers']:
        assert offer['price_basis'] == 'item_price_only'
        assert offer['fees'] == {
            'shipping': {'status': 'not_quoted', 'amount_cents': None},
            'tax': {'status': 'not_quoted', 'amount_cents': None},
        }
    # Commercial changes stay live, not copied into Offer rows.
    products['beta'].price_cents = 500
    await db_session.commit()
    r = await client.get(url, params=params)
    assert [o['price_cents'] for o in r.json()['offers']] == [500,1000]
    # Identity edits require another curator review; no automatic relinking.
    products['beta'].name = 'Different model'
    await db_session.commit()
    r = await client.get(url, params=params)
    assert [o['shop'] for o in r.json()['offers']] == ['alpha']
    variant.options = {'Layout':'Other'}
    await db_session.commit()
    r = await client.get(url, params=params)
    assert r.json()['catalog_product'] is None


async def test_offer_admin_authorization_exact_sku_and_revocation(client, db_session):
    products, admin, master, variant = await setup(client, db_session)
    _, buyer = await _register(client,'buyer-curator-test@example.com','buyer-curator')
    body = {'catalog_product_id':master,'shop':'alpha','product_id':products['alpha'].id,'identity_hash':'0'*64,
            'reason': 'authorization review'}
    assert (await client.post('/v1/shop/marketplace/admin/offers',json=body)).status_code == 401
    assert (await client.post('/v1/shop/marketplace/admin/offers',headers=buyer,json=body)).status_code == 403
    assert (await client.get('/v1/shop/marketplace/admin/products',headers=buyer)).status_code == 403
    assert (await client.post('/v1/shop/marketplace/admin/offers',headers=admin,json=body)).status_code == 422
    wrong = {**body,'product_id':products['beta'].id}
    assert (await client.post('/v1/shop/marketplace/admin/offers',headers=admin,json=wrong)).status_code == 404
    body['variant_id'] = variant.id
    body['identity_hash'] = (await client.get('/v1/shop/marketplace/admin/source',headers=admin,params={'shop':'alpha','product_id':products['alpha'].id,'variant_id':variant.id})).json()['identity_hash']
    r = await client.post('/v1/shop/marketplace/admin/offers',headers=admin,json=body)
    assert r.status_code == 200,r.text
    offer_id=r.json()['id']
    assert (await client.delete(f'/v1/shop/marketplace/admin/offers/{offer_id}',headers=admin)).status_code == 200
    r = await client.get(f"/v1/shop/marketplace/product-offers/{products['alpha'].id}",params={'shop':'alpha','variant_id':variant.id})
    assert r.json()['offers'] == []


async def test_offer_audit_history_pagination_reason_and_batch_validation(client, db_session):
    products, admin, master, variant = await setup(client, db_session)
    source = await client.get('/v1/shop/marketplace/admin/source', headers=admin, params={
        'shop': 'alpha', 'product_id': products['alpha'].id, 'variant_id': variant.id,
    })
    approved = await client.post('/v1/shop/marketplace/admin/offers', headers=admin, json={
        'catalog_product_id': master, 'shop': 'alpha', 'product_id': products['alpha'].id,
        'variant_id': variant.id, 'identity_hash': source.json()['identity_hash'],
        'reason': 'history review',
    })
    assert approved.status_code == 200, approved.text
    offer_id = approved.json()['id']
    queue = await client.get('/v1/shop/marketplace/admin/offers', headers=admin,
                             params={'page': 1, 'page_size': 1, 'active': 'true'})
    assert queue.status_code == 200, queue.text
    assert queue.json()['total'] == 1
    quality = queue.json()['offers'][0]['source_quality']
    assert quality['complete'] is False
    assert {'description', 'image_url', 'category_id'} <= set(quality['missing'])
    batch = await client.post('/v1/shop/marketplace/admin/offers/validate', headers=admin,
                              json={'offer_ids': [offer_id, 'missing-offer']})
    assert batch.status_code == 200, batch.text
    results = batch.json()['results']
    assert results[0]['offer_id'] == offer_id
    assert results[0]['valid'] is True
    assert results[0]['issues'] == []
    assert results[0]['source_quality'] == quality
    assert results[1] == {'offer_id': 'missing-offer', 'valid': False,
                          'issues': ['offer_not_found']}
    revoked = await client.post(f'/v1/shop/marketplace/admin/offers/{offer_id}/revoke',
                                headers=admin, json={'reason': 'duplicate listing'})
    assert revoked.status_code == 200, revoked.text
    history = await client.get(f'/v1/shop/marketplace/admin/offers/{offer_id}/history',
                               headers=admin, params={'page': 1, 'page_size': 1})
    assert history.status_code == 200, history.text
    assert history.json()['total'] == 2
    assert history.json()['history'][0]['action'] == 'revoked'
    assert history.json()['history'][0]['reason'] == 'duplicate listing'
    assert history.json()['history'][0]['reviewed_by']
    assert history.json()['history'][0]['source_snapshot']
    history_page_2 = await client.get(f'/v1/shop/marketplace/admin/offers/{offer_id}/history',
                                      headers=admin, params={'page': 2, 'page_size': 1})
    assert history_page_2.status_code == 200, history_page_2.text
    assert history_page_2.json()['history'][0]['action'] == 'approved'
    assert history_page_2.json()['history'][0]['reason'] == 'history review'
    assert history_page_2.json()['history'][0]['reviewed_by']
    assert history_page_2.json()['history'][0]['source_snapshot']


async def test_review_snapshot_race_and_offer_eligibility(client, db_session):
    products, admin, master, variant = await setup(client, db_session)
    base = '/v1/shop/marketplace'
    async def approval(slug, variant_id='', condition='new'):
        snapshot = (await client.get(base+'/admin/source',headers=admin,params={
            'shop':slug,'product_id':products[slug].id,'variant_id':variant_id})).json()
        return {'catalog_product_id':master,'shop':slug,'product_id':products[slug].id,
                'variant_id':variant_id,'condition':condition,'identity_hash':snapshot['identity_hash'],
                'reason':'snapshot race review'}
    alpha_body=await approval('alpha',variant.id)
    variant.options={'Layout':'UK'}
    await db_session.commit()
    assert (await client.post(base+'/admin/offers',headers=admin,json=alpha_body)).status_code == 409
    alpha_body=await approval('alpha',variant.id)
    assert (await client.post(base+'/admin/offers',headers=admin,json=alpha_body)).status_code == 200
    beta_body=await approval('beta',condition='used')
    assert (await client.post(base+'/admin/offers',headers=admin,json=beta_body)).status_code == 200
    euro_body=await approval('euro')
    assert (await client.post(base+'/admin/offers',headers=admin,json=euro_body)).status_code == 200
    url=base+f"/product-offers/{products['alpha'].id}"
    params={'shop':'alpha','variant_id':variant.id}
    assert [o['shop'] for o in (await client.get(url,params=params)).json()['offers']] == ['alpha']
    beta_body['condition']='new'
    assert (await client.post(base+'/admin/offers',headers=admin,json=beta_body)).status_code == 200
    products['beta'].stock=0
    await db_session.commit()
    assert [o['shop'] for o in (await client.get(url,params=params)).json()['offers']] == ['alpha']
    products['beta'].stock=10
    shop=await db_session.scalar(select(SellerShop).where(SellerShop.store_slug=='beta'))
    shop.status='suspended'
    await db_session.commit()
    assert [o['shop'] for o in (await client.get(url,params=params)).json()['offers']] == ['alpha']
