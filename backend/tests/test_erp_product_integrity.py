"""Product-center write contracts against the real ERP/Catalog routes."""
import pytest
from sqlalchemy import select, func
from test_erp_api import _register, _make_product, _catalog_projection
from test_sku_commerce_flow import _merchant, _storage, PNG
from MAPstore.backend.domain.erp_models import ErpStockMovement


async def test_count_absolute_zero_gain_stale_and_replay(client):
    from thor_platform import db as db_mod
    reg, h = await _register(client, "count-integrity@example.com", "count")
    pid = await _make_product(client, db_mod, reg["tenant_id"], stock=20)
    async def snapshot():
        r = await client.get('/v1/erp/inventory/snapshot', headers=h, params={'product_id':pid})
        assert r.status_code == 200, r.text
        return r.json()
    async def count(qty, op, snap):
        return await client.post('/v1/erp/inventory/movement', headers=h, json={
            'product_id':pid, 'type':'adjust', 'qty':qty, 'operation_id':op,
            'expected_qty':snap['qty'], 'expected_locked_qty':snap['locked_qty']})
    s = await snapshot()
    first = await count(18, 'count-1', s)
    assert first.status_code == 200, first.text
    assert first.json()['qty'] == 18
    assert (await count(18, 'count-1', s)).json() == first.json()
    assert (await count(17, 'count-1', s)).status_code == 409
    assert (await count(17, 'stale', s)).status_code == 409
    assert (await count(25, 'gain', await snapshot())).status_code == 200
    assert (await count(0, 'zero', await snapshot())).status_code == 200
    assert (await _catalog_projection(db_mod, reg['tenant_id'], pid))['stock'] == 0
    async with db_mod.SessionLocal() as db:
        assert await db.scalar(select(func.count()).select_from(ErpStockMovement).where(ErpStockMovement.product_id == pid)) == 3


async def test_duplicate_inbound_and_reserved_count_guard(client):
    from thor_platform import db as db_mod
    from MAPstore.backend.domain.catalog_models import Product
    reg,h = await _register(client, 'receipt-integrity@example.com', 'receipts')
    pid = await _make_product(client, db_mod, reg['tenant_id'], stock=5)
    async with db_mod.SessionLocal() as db:
        p = await db.get(Product,pid); p.reserved_stock=3; await db.commit()
    s=(await client.get('/v1/erp/inventory/snapshot', headers=h,params={'product_id':pid})).json()
    assert s['qty'] == 8 and s['locked_qty'] == 3
    body={'product_id':pid,'qty':2,'type':'adjust','operation_id':'under-reserved','expected_qty':8,'expected_locked_qty':3}
    assert (await client.post('/v1/erp/inventory/movement',headers=h,json=body)).status_code==409
    body={'product_id':pid,'qty':2,'type':'in','operation_id':'in-once'}
    for _ in range(2):
        r=await client.post('/v1/erp/inventory/movement',headers=h,json=body)
        assert r.status_code==200,r.text
    assert (await _catalog_projection(db_mod,reg['tenant_id'],pid))['stock']==7


async def test_stale_product_rejected_and_translation_deleted(client,db_session):
    reg,h,cid = await _merchant(client,db_session)
    r=await client.post('/v1/erp/products',headers=h,json={'name':'Original','price_cents':1000,'category_id':cid,'active':False,'names':{'zh':'原名'}})
    assert r.status_code==200,r.text
    pid=r.json()['id']; url=f'/v1/erp/products/{pid}'
    old=(await client.get(url,headers=h)).json()['product']
    a=await client.put(url,headers=h,json={'price_cents':1500,'expected_version':old['edit_version']})
    assert a.status_code==200,a.text
    stale=await client.put(url,headers=h,json={'name':'New','price_cents':1000,'expected_version':old['edit_version']})
    assert stale.status_code==409,stale.text
    now=(await client.get(url,headers=h)).json()['product']
    r=await client.put(url,headers=h,json={'names':{'zh':''},'expected_version':now['edit_version']})
    assert r.status_code==200,r.text
    after=(await client.get(url,headers=h)).json()['product']
    assert 'zh' not in after['names'] and after['price_cents']==1500


async def test_variant_image_draft_does_not_change_binding(client,db_session,monkeypatch):
    reg,h,cid = await _merchant(client,db_session); _storage(monkeypatch)
    pid=(await client.post('/v1/erp/products',headers=h,json={'name':'Draft image','price_cents':1000,'category_id':cid,'active':False,'option_names':['Size']})).json()['id']
    r=await client.post(f'/v1/erp/products/{pid}/variants',headers=h,json={'sku':'IMG-S','options':{'Size':'S'},'image_url':'/old.png','active':True})
    assert r.status_code==200,r.text
    vid=r.json()['id']
    r=await client.post(f'/v1/erp/variants/{vid}/image?draft=true',headers=h,files={'file':('new.png',PNG,'image/png')})
    assert r.status_code==200,r.text
    detail=(await client.get(f'/v1/erp/products/{pid}',headers=h)).json()
    assert detail['variants'][0]['image_url']=='/old.png'
    assert (await client.put(f'/v1/erp/products/{pid}/variants/{vid}',headers=h,json={'image_url':r.json()['url']})).status_code==200
    detail=(await client.get(f'/v1/erp/products/{pid}',headers=h)).json()
    assert detail['variants'][0]['image_url'] != '/old.png'


async def test_transfer_receipt_and_sku_selection_guard(client):
    from thor_platform import db as db_mod
    from MAPstore.backend.domain.catalog_models import ProductVariant
    reg,h=await _register(client,'transfer-integrity@example.com','transfer-integrity')
    pid=await _make_product(client,db_mod,reg['tenant_id'],stock=10)
    wh=[]
    for code in ['SRC','DST']:
        r=await client.post('/v1/erp/warehouses',headers=h,json={'name':code,'code':code})
        assert r.status_code==200,r.text
        rows=(await client.get('/v1/erp/warehouses',headers=h)).json()['warehouses']
        wh.append(next(w['id'] for w in rows if w['code']==code))
    body={'product_id':pid,'qty':3,'from_warehouse_id':wh[0],'to_warehouse_id':wh[1],'operation_id':'transfer-once'}
    for _ in range(2):
        r=await client.post('/v1/erp/inventory/transfer',headers=h,json=body)
        assert r.status_code==200,r.text
    for wid,expected in zip(wh,[7,3]):
        r=await client.get('/v1/erp/inventory/snapshot',headers=h,params={'product_id':pid,'warehouse_id':wid})
        assert r.json()['qty']==expected,r.text
    async with db_mod.SessionLocal() as db:
        db.add(ProductVariant(tenant_id=reg['tenant_id'],product_id=pid,sku='REQUIRE-SKU',options={'Size':'S'},stock=1))
        await db.commit()
    r=await client.post('/v1/erp/inventory/movement',headers=h,json={'product_id':pid,'qty':1,'type':'in','operation_id':'missing-sku'})
    assert r.status_code==422,r.text
