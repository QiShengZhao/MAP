"""Product-type acceptance through tenant-authenticated merchant and buyer APIs."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select
from fastapi import HTTPException
from test_sku_commerce_flow import _merchant, _storage
from test_shop_variants import _patch_stripe, ADDR
from test_erp_api import _register
from thor.platform.infra.service_client import catalog_client
from MAPstore.backend.domain.commerce_order_models import Order, OrderItem
from MAPstore.services.sale_policy import policy, validate_sale_policy, review_digest


async def create(client, headers, category, cfg, **kwargs):
    r = await client.post('/v1/erp/products', headers=headers, json={
        'name': 'Type acceptance fixture', 'category_id': category, 'price_cents': 2000,
        'payment_provider': 'stripe', 'active': False, 'sale_policy': cfg, **kwargs})
    assert r.status_code == 200, r.text
    return r.json()['id']


async def publish(client, headers, pid):
    r = await client.put(f'/v1/erp/products/{pid}', headers=headers, json={'active': True})
    assert r.status_code == 200, r.text


async def buy(client, pid, **kwargs):
    return await client.post('/v1/shop/orders', json={
        'product_id': pid, 'shop': 'sku-merchant', 'guest_email': 'type-buyer@example.com',
        'address': ADDR, **kwargs})


async def test_private_digital_delivery_paid_owner_and_refund(client, db_session, monkeypatch):
    reg, headers, category = await _merchant(client, db_session)
    files = _storage(monkeypatch); calls = []; _patch_stripe(monkeypatch, calls)
    pid = await create(client, headers, category, {'kind': 'digital'})
    assert (await client.put(f'/v1/erp/products/{pid}', headers=headers, json={'active': True})).status_code == 422
    r = await client.post(f'/v1/erp/products/{pid}/delivery-file', headers=headers,
        files={'file': ('guide.txt', b'Paid immutable content', 'text/plain')})
    assert r.status_code == 200, r.text
    await publish(client, headers, pid)
    public = (await client.get(f'/v1/shop/products/{pid}?shop=sku-merchant')).json()
    assert public['in_stock'] and 'digital_key' not in public['sale_policy']
    response = await buy(client, pid)
    assert response.status_code == 200, response.text
    data = response.json(); oid = data.get('order_id') or data['id']; token = data['guest_token']
    order = await db_session.scalar(select(Order).where(Order.id == oid))
    item = await db_session.scalar(select(OrderItem).where(OrderItem.order_id == oid))
    assert order.shipping_fee_cents == 0
    path = f'/v1/shop/orders/{oid}/items/{item.id}/download'
    assert (await client.post(path, json={'guest_token': token})).status_code == 403
    order.status = 'paid'; order.paid_at = datetime.utcnow(); await db_session.commit()
    assert (await client.post(path, json={'guest_token': 'wrong'})).status_code == 404
    r = await client.post(path, json={'guest_token': token})
    assert r.status_code == 200, r.text
    assert r.content == b'Paid immutable content' and r.headers['cache-control'] == 'private, no-store'
    # Replacing merchant content must not alter the file purchased on this order.
    await client.post(f'/v1/erp/products/{pid}/delivery-file', headers=headers,
        files={'file': ('new.txt', b'New version', 'text/plain')})
    assert (await client.post(path, json={'guest_token': token})).content == b'Paid immutable content'
    order.refunded_cents = 2000; order.status = 'refunded'; await db_session.commit()
    assert (await client.post(path, json={'guest_token': token})).status_code == 403


async def test_customization_required_and_immutable_order_snapshot(client, db_session, monkeypatch):
    reg, headers, category = await _merchant(client, db_session); _patch_stripe(monkeypatch, [])
    pid = await create(client, headers, category, {'kind': 'custom', 'production_days': 5,
        'custom_fields': [{'key': 'engraving', 'label': 'Engraving', 'max_length': 12}]}, stock=5)
    await publish(client, headers, pid)
    assert (await buy(client, pid)).status_code == 422
    r = await buy(client, pid, customization={'engraving': ' Alice '})
    assert r.status_code == 200, r.text
    oid = r.json().get('order_id') or r.json()['id']
    item = await db_session.scalar(select(OrderItem).where(OrderItem.order_id == oid))
    assert item.customization == {'engraving': 'Alice'} and item.sale_snapshot['production_days'] == 5
    detail = await client.get(f'/v1/erp/shop/orders/{oid}', headers=headers)
    assert detail.status_code == 200, detail.text
    assert detail.json()['order']['items'][0]['customization'] == {'engraving':'Alice'}
    assert detail.json()['order']['items'][0]['sale_snapshot']['production_days'] == 5


async def test_preorder_quota_is_not_physical_stock_and_cancels(client, db_session, monkeypatch):
    reg, headers, category = await _merchant(client, db_session); _patch_stripe(monkeypatch, [])
    now = datetime.now(timezone.utc)
    cfg = {'kind': 'preorder', 'sale_starts_at': (now - timedelta(days=1)).isoformat(),
        'sale_ends_at': (now + timedelta(days=3)).isoformat(),
        'dispatch_by': (now + timedelta(days=10)).isoformat(), 'preorder_capacity': 2}
    pid = await create(client, headers, category, cfg, stock=0)
    await publish(client, headers, pid)
    r = await buy(client, pid, qty=2)
    assert r.status_code == 200, r.text
    p = await catalog_client.product(tenant_id=reg['tenant_id'], product_id=pid)
    assert p['stock'] == 0 and p['reserved_stock'] == 0 and p['preorder_reserved'] == 2
    assert (await buy(client, pid)).status_code == 409
    r = await client.post('/v1/shop/guest/orders/cancel', json={'order_no':r.json()['order_no'], 'token':r.json()['guest_token']})
    assert r.status_code == 200, r.text
    assert (await catalog_client.product(tenant_id=reg['tenant_id'], product_id=pid))['preorder_reserved'] == 0


def test_review_digest_invalidates_changed_evidence():
    p = {'tenant_id': 't', 'sale_policy': {'shipping_flags':['battery'], 'markets':['US']},
         'certifications':[{'type':'UN38.3', 'number':'fixture', 'markets':['US'], 'document_key':'certificates/t/fixture', 'document_sha256':'a'*64}], 'name':'fixture'}
    with pytest.raises(HTTPException): validate_sale_policy(p, country='US')
    p['sale_review'] = {'status':'approved', 'digest':review_digest(p)}
    validate_sale_policy(p, country='US')
    p['name'] = 'a different product'
    with pytest.raises(HTTPException): validate_sale_policy(p, country='US')


async def test_distinct_customizations_reserve_combined_stock(client, db_session, monkeypatch):
    reg, headers, category = await _merchant(client, db_session); _patch_stripe(monkeypatch, [])
    pid = await create(client, headers, category, {'kind':'custom', 'production_days':3,
        'custom_fields':[{'key':'name','label':'Name'}]},stock=5)
    await publish(client, headers, pid)
    r = await client.post('/v1/shop/orders',json={'shop':'sku-merchant','guest_email':'different@example.com','address':ADDR,
        'items':[{'product_id':pid,'qty':1,'customization':{'name':'Alice'}},{'product_id':pid,'qty':2,'customization':{'name':'Bob'}}]})
    assert r.status_code == 200, r.text
    oid=r.json().get('order_id') or r.json()['id']
    items=(await db_session.scalars(select(OrderItem).where(OrderItem.order_id==oid))).all()
    assert sorted((i.customization['name'],i.qty) for i in items)==[('Alice',1),('Bob',2)]
    product=await catalog_client.product(tenant_id=reg['tenant_id'],product_id=pid)
    assert product['stock']==2 and product['reserved_stock']==3


async def test_lot_receipt_expiry_and_idempotent_consumption(client, db_session, monkeypatch):
    from thor_platform import db as db_mod
    from test_erp_api import _catalog_projection
    from MAPstore.backend.domain.d3_inventory_integrity import ErpInventoryLot
    from MAPstore.services.shop_erp.stock_ops import atomic_adjust_stock, InsufficientStockError
    reg, headers, category=await _merchant(client,db_session)
    tid=reg['tenant_id']; _patch_stripe(monkeypatch,[])
    await client.post('/v1/erp/warehouses',headers=headers,json={'name':'Lot warehouse','code':'LOT','is_default':True})
    wh=(await client.get('/v1/erp/warehouses',headers=headers)).json()['warehouses']
    wid=next(w['id'] for w in wh if w['code']=='LOT')
    pid=await create(client,headers,category,{'kind':'physical','lot_tracking':True,'minimum_shelf_life_days':5})
    receipt={'product_id':pid,'warehouse_id':wid,'lot_no':'BATCH-001','qty':5,
        'expires_at':(datetime.now(timezone.utc)+timedelta(days=30)).isoformat()}
    for _ in range(2):
        r=await client.post('/v1/erp/inventory-integrity/lots/receive',headers=headers,json=receipt)
        assert r.status_code==200,r.text
    await _catalog_projection(db_mod,tid,pid)
    await publish(client,headers,pid)
    p=await catalog_client.product(tenant_id=tid,product_id=pid)
    assert p['stock']==5
    expired=ErpInventoryLot(tenant_id=tid,product_id=pid,warehouse_id=wid,lot_no='EXPIRED',qty=99,expires_at=datetime.utcnow()-timedelta(days=1))
    db_session.add(expired);await db_session.commit()
    r=await buy(client,pid,qty=5);assert r.status_code==200,r.text
    assert (await buy(client,pid)).status_code==409
    for _ in range(2):
        await atomic_adjust_stock(db_session,tid,wid,pid,'',-2,'fulfill_out','isolated verification',ref_id='lot-fulfill')
        await db_session.commit()
    lot=await db_session.scalar(select(ErpInventoryLot).where(ErpInventoryLot.product_id==pid,ErpInventoryLot.lot_no=='BATCH-001'))
    await db_session.refresh(lot);await db_session.refresh(expired)
    assert lot.qty==3 and lot.locked_qty==0 and expired.qty==99


async def test_subscription_checkout_renewal_failure_cancel_and_refund(client, db_session, monkeypatch):
    import json, time
    from MAPstore.backend.platform_services.stripe_shop import StripeShopClient
    from MAPstore.backend.platform_services.payment.stripe import StripePaymentProvider
    from MAPstore.services.shop_order.internal_api import stripe_webhook
    from MAPstore.backend.domain.commerce_order_models import ShopSubscription, ShopSubscriptionInvoice
    from test_stripe_webhook_receipts import _request
    reg, headers, category=await _merchant(client,db_session);_storage(monkeypatch);_patch_stripe(monkeypatch,[])
    pid=await create(client,headers,category,{'kind':'subscription','interval':'month','interval_count':1})
    assert (await client.post(f'/v1/erp/products/{pid}/delivery-file',headers=headers,files={'file':('member.txt',b'Paid subscription content','text/plain')})).status_code==200
    await publish(client,headers,pid)
    response=await buy(client,pid);assert response.status_code==200,response.text
    checkout=response.json();oid=checkout.get('order_id') or checkout['id'];token=checkout['guest_token']
    order=await db_session.scalar(select(Order).where(Order.id==oid))
    item=await db_session.scalar(select(OrderItem).where(OrderItem.order_id==oid))
    iid = item.id
    now=int(time.time())
    remote={'id':'sub_fixture','metadata':{'order_no':order.order_no},'customer':'cus_fixture','status':'active',
        'items':{'data':[{'current_period_end':now+3600}]},'latest_invoice':'in_first','cancel_at_period_end':False}
    def invoice(iid, pi, status='paid'):
        return {'id':iid,'parent':{'subscription_details':{'subscription':'sub_fixture'}},'status':status,
            'currency':'usd','amount_paid':2000 if status=='paid' else 0,
            'payments':{'data':[{'status':'paid','payment':{'type':'payment_intent','payment_intent':pi}}]} if status=='paid' else {'data':[]}}
    invoices={'in_first':invoice('in_first','pi_first'),'in_renewal':invoice('in_renewal','pi_renewal')}
    session={'id':order.stripe_session_id,'mode':'subscription','payment_status':'paid','subscription':'sub_fixture',
        'invoice':'in_first','amount_total':2000,'currency':'usd','metadata':{'order_no':order.order_no}}
    async def get_session(self,*args):return session
    async def billing(self,method,resource,ref='',**kw):
        if resource=='subscriptions':
            if method=='POST':remote['cancel_at_period_end']=True
            return remote
        if resource=='invoices':return invoices[ref]
        if resource=='payment_intents':return {'currency':'usd','latest_charge':{'amount_refunded':2000}}
        raise AssertionError(resource)
    monkeypatch.setattr(StripeShopClient,'get_session',get_session);monkeypatch.setattr(StripeShopClient,'billing_request',billing)
    monkeypatch.setattr(StripePaymentProvider,'verify_webhook',lambda self,payload,sig:json.loads(payload))
    async def send(name,obj,eventid):
        raw=json.dumps({'id':eventid,'type':name,'data':{'object':obj}}).encode()
        assert (await stripe_webhook(_request(raw),db_session)).status_code==200
    await send('checkout.session.completed',session,'evt_sub_checkout')
    await send('checkout.session.completed',session,'evt_sub_checkout')
    path=f'/v1/shop/orders/{oid}/items/{iid}/download'
    assert (await client.post(path,json={'guest_token':token})).content==b'Paid subscription content'
    remote.update(status='past_due',latest_invoice='in_renewal');invoices['in_renewal']=invoice('in_renewal','',status='open')
    await send('invoice.payment_failed',invoices['in_renewal'],'evt_sub_failed')
    assert (await client.post(path,json={'guest_token':token})).status_code==403
    remote['status']='active';invoices['in_renewal']=invoice('in_renewal','pi_renewal')
    await send('invoice.paid',invoices['in_renewal'],'evt_sub_renewed')
    # A delayed failure event re-reads the paid current invoice, rather than revoking renewal.
    await send('invoice.payment_failed',invoice('in_renewal','',status='open'),'evt_sub_late_failure')
    assert (await client.post(path,json={'guest_token':token})).status_code==200
    response=await client.post(f'/v1/shop/orders/{oid}/subscription/cancel',json={'guest_token':token})
    assert response.status_code==200 and response.json()['cancel_at_period_end']
    assert (await client.post(path,json={'guest_token':token})).status_code==200
    await send('charge.refunded',{'id':'ch_renewal','payment_intent':'pi_renewal','amount':2000,'amount_refunded':2000,'currency':'usd'},'evt_sub_refund')
    assert (await client.post(path,json={'guest_token':token})).status_code==403
    receipts=(await db_session.scalars(select(ShopSubscriptionInvoice).where(ShopSubscriptionInvoice.order_id==oid))).all()
    assert len(receipts)==2


async def test_document_review_authority_reclassification_and_expiry(client, db_session, monkeypatch):
    from MAPstore.services.shop_catalog.api import review_product_sale, SaleReviewIn, sale_review_queue
    from MAPstore.runtime.auth import AuthContext
    reg, headers, category = await _merchant(client, db_session)
    _storage(monkeypatch)
    pid = await create(client, headers, category, {'regulated_category':'cosmetic','lot_tracking':True,'markets':['US']})
    upload = await client.post(f'/v1/erp/products/{pid}/compliance-files',headers=headers,
        files={'file':('evidence.txt',b'Isolated test evidence, not a real certificate','text/plain')})
    assert upload.status_code == 200, upload.text
    certificate = {'type':'test-evidence','number':'TEST-ONLY','markets':['US'],
        'expires_at':(datetime.now(timezone.utc)+timedelta(days=30)).date().isoformat(),**upload.json()}
    response = await client.put(f'/v1/erp/products/{pid}',headers=headers,json={'certifications':[certificate]})
    assert response.status_code == 200, response.text
    product = await catalog_client.product(tenant_id=reg['tenant_id'],product_id=pid,db=db_session)
    assert (await client.post(f'/v1/shop/catalog-admin/products/{pid}/sale-review',headers=headers,
        json={'tenant_id':reg['tenant_id'],'approved':True,'note':'Merchant cannot self-approve'})).status_code == 403
    reviewer=AuthContext(user_id='isolated-reviewer',tenant_id='platform',role='admin',is_platform_admin=True)
    await review_product_sale(pid,SaleReviewIn(tenant_id=reg['tenant_id'],approved=True,note='Test review'),reviewer,db_session)
    await publish(client,headers,pid)
    queue=await sale_review_queue(reviewer,db_session,offset=0,limit=50)
    assert any(row['id']==pid for row in queue['items'])
    # Relabeling a restricted product does not erase its review requirement.
    response=await client.put(f'/v1/erp/products/{pid}',headers=headers,json={'active':False,'sale_policy':{'kind':'physical'}})
    assert response.status_code == 200, response.text
    assert (await client.put(f'/v1/erp/products/{pid}',headers=headers,json={'active':True})).status_code == 422
    product['certifications']=[{**certificate,'expires_at':'2000-01-01'}]
    product['sale_review']={'status':'approved','digest':review_digest(product)}
    with pytest.raises(HTTPException, match='expired'):
        validate_sale_policy(product,publishing=True)


async def test_nonphysical_parcel_rejected(db_session):
    from MAPstore.services.shop_erp.sale_fulfillment import validate_fulfillment_goods
    for items in ([],[{'id':'item','product_id':'digital','sale_snapshot':{'kind':'digital'}}]):
        with pytest.raises(HTTPException,match='physical order line'):
            await validate_fulfillment_goods(db_session,'merchant',{'items':items},'carrier')


async def test_real_stripe_subscription_form_contract(monkeypatch):
    import httpx
    from urllib.parse import parse_qs
    from MAPstore.backend.platform_services.stripe_shop import StripeShopClient, StripeShopError
    captured={}
    def respond(request):
        captured.update(parse_qs(request.content.decode()))
        assert request.headers['Idempotency-Key']=='recurring-form'
        return httpx.Response(200,json={'id':'cs_test_form','mode':'subscription'})
    real=httpx.AsyncClient
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kwargs:real(transport=httpx.MockTransport(respond),**kwargs))
    provider=StripeShopClient(api_key='sk_test_isolated')
    await provider.create_checkout_session('SHOP-ISOLATED','USD',[{'name':'Content','unit_amount':2000,'quantity':1}],0,
        success_url='https://example.test/success',metadata={'sale_kind':'subscription','interval':'month','interval_count':'1'},idempotency_key='recurring-form')
    assert captured['mode']==['subscription']
    assert captured['subscription_data[metadata][order_no]']==['SHOP-ISOLATED']
    assert captured['line_items[0][price_data][recurring][interval]']==['month']
    assert not any(key.startswith(('payment_intent_data','shipping_address_collection')) for key in captured)
    with pytest.raises(StripeShopError):
        await provider.create_checkout_session('SHOP-INVALID','USD',[],500,
            metadata={'sale_kind':'subscription','interval':'year','interval_count':'12'})


def test_nonphysical_and_preorder_do_not_revive_disabled_skus():
    from MAPstore.backend.domain.catalog_models import Product
    from MAPstore.services.shop_catalog.api import _product_public
    now=datetime.now(timezone.utc)
    product=Product(id='availability',tenant_id='merchant',name='Availability test',price_cents=100,
        currency='USD',stock=5,option_names=['Edition'],sale_policy={'kind':'digital'})
    assert _product_public(product,[])['in_stock'] is False
    product.option_names=[]
    assert _product_public(product,[])['in_stock'] is True
    product.sale_policy={'kind':'preorder','preorder_capacity':3,'sale_starts_at':(now+timedelta(days=1)).isoformat(),
        'sale_ends_at':(now+timedelta(days=2)).isoformat(),'dispatch_by':(now+timedelta(days=3)).isoformat()}
    assert _product_public(product,[])['in_stock'] is False
    product.sale_policy={**product.sale_policy,'sale_starts_at':(now-timedelta(days=1)).isoformat()}
    assert _product_public(product,[])['in_stock'] is True
