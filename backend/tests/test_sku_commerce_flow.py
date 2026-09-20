"""Real service-route/owner-DB integration. Storage and payment adapters are unit-test doubles.

Merchant product/variant/gallery/stock APIs and customer order APIs are not mocked.
Business setup is isolated test data, never published into the production catalog.
"""
import base64
import pytest
from fastapi import HTTPException
from sqlalchemy import select
from thor.domain.models import SellerShop
from MAPstore.backend.domain.catalog_models import Product, ProductVariant, ShopCategory
from MAPstore.backend.domain.commerce_order_models import ShippingZone
from test_erp_api import _register, _catalog_projection
from test_shop_variants import _patch_stripe, ADDR

PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aH1sAAAAASUVORK5CYII=')

async def _merchant(client, db_session):
    reg, headers = await _register(client, 'sku-merchant@example.com', 'SKU Merchant')
    tid = reg['tenant_id']
    category = ShopCategory(tenant_id=tid, name='Clothing', slug='clothing')
    db_session.add_all([category, SellerShop(tenant_id=tid,store_name='SKU Merchant',store_slug='sku-merchant',status='active'),
        ShippingZone(tenant_id=tid,name='US test zone',countries=['US'],base_fee_cents=500)])
    await db_session.commit()
    return reg, headers, category.id


def _storage(monkeypatch):
    from thor_platform.object_storage import object_storage
    files = {}
    async def put(key, data, mime='image/png'): files[key] = data
    async def get(key): return files[key]
    async def delete(key): files.pop(key, None)
    monkeypatch.setattr(object_storage, 'put', put)
    monkeypatch.setattr(object_storage, 'get', get)
    monkeypatch.setattr(object_storage, 'delete', delete)
    return files


async def test_upload_publish_select_buy_cancel_exact_sku(client, db_session, monkeypatch):
    from thor_platform import db as db_mod
    from thor.platform.infra.service_client import catalog_client
    from MAPstore.services.shop_order.erp_stock_outbox import dispatch_pending_stock_adjustments
    from MAPstore.backend.domain.erp_models import ErpInventory
    reg, headers, category_id = await _merchant(client, db_session)
    _storage(monkeypatch)
    payment_items=[]
    _patch_stripe(monkeypatch,payment_items)
    created=await client.post('/v1/erp/products',headers=headers,json={
        'name':'Cotton test shirt','price_cents':2000,'currency':'USD','category_id':category_id,
        'description':'Isolated SKU integration fixture','option_names':['Color','Size'],
        'stock':0,'weight_g':200,'active':False})
    assert created.status_code==200,created.text
    pid=created.json()['id']
    detail_url=f'/v1/shop/products/{pid}?shop=sku-merchant'
    assert (await client.get(detail_url)).status_code==404
    image_rows=[]
    for name in ['front','back']:
        uploaded=await client.post(f'/v1/erp/products/{pid}/images',headers=headers,files={'file':(name+'.png',PNG,'image/png')})
        assert uploaded.status_code==200,uploaded.text
        image_rows.append(uploaded.json())
    response=await client.post(f'/v1/erp/products/{pid}/variants/matrix',headers=headers,json={
        'option_names':['Color','Size'],'variants':[
          {'sku':'SHIRT-RED-S','options':{'Color':'Red','Size':'S'},'price_cents':2000,'stock':4},
          {'sku':'SHIRT-BLUE-M','options':{'Color':'Blue','Size':'M'},'price_cents':2500,'stock':5}]})
    assert response.status_code==200,response.text
    red,blue=response.json()['variants']
    # The exact SKU route must work without enumerating any product pages.
    async def forbidden_scan(*args,**kwargs): raise AssertionError('SKU image upload must not scan first 500 products')
    monkeypatch.setattr(catalog_client,'tenant_products',forbidden_scan)
    response=await client.post(f"/v1/erp/variants/{blue['id']}/image",headers=headers,files={'file':('blue.png',PNG,'image/png')})
    assert response.status_code==200,response.text
    sku_image=response.json()['url']
    assert (await client.get(sku_image)).content==PNG
    # Updating a price alone must retain the image, options, enabled state and inventory.
    response=await client.put(f"/v1/erp/products/{pid}/variants/{blue['id']}",headers=headers,json={'price_cents':2700})
    assert response.status_code==200,response.text
    response=await client.put(f'/v1/erp/products/{pid}',headers=headers,json={'active':True})
    assert response.status_code==200,response.text
    detail=(await client.get(detail_url)).json()
    assert [x['url'] for x in detail['images']]==[x['url'] for x in image_rows]
    selected=next(v for v in detail['variants'] if v['id']==blue['id'])
    assert selected['image_url']==sku_image and selected['price_cents']==2700
    assert selected['options']=={'Color':'Blue','Size':'M'} and selected['stock']==5
    response=await client.post('/v1/erp/inventory/movement',headers=headers,json={
        'product_id':pid,'variant_id':blue['id'],'qty':2,'type':'in','reason':'test stock receipt','ref_id':'sku-flow-receipt'})
    assert response.status_code==200,response.text
    await _catalog_projection(db_mod,reg['tenant_id'],pid)
    _,buyer_headers=await _register(client,'sku-buyer@example.com','SKU Buyer')
    response=await client.post('/v1/shop/orders',headers=buyer_headers,json={
        'shop':'sku-merchant','product_id':pid,'variant_id':blue['id'],'qty':2,'address':ADDR})
    assert response.status_code==200,response.text
    oid=response.json()['order_id'] if 'order_id' in response.json() else response.json()['id']
    detail=(await client.get(f'/v1/shop/orders/{oid}',headers=buyer_headers)).json()
    item=detail['items'][0]
    assert item['variant_id']==blue['id'] and item['variant_sku']=='SHIRT-BLUE-M'
    assert item['unit_price_cents']==2700 and item['qty']==2
    assert (await catalog_client.variant(tenant_id=reg['tenant_id'],variant_id=red['id']))['stock']==4
    reserved=await catalog_client.variant(tenant_id=reg['tenant_id'],variant_id=blue['id'])
    assert reserved['stock']==5 and reserved['reserved_stock']==2
    assert await dispatch_pending_stock_adjustments() == 1
    inventory = await db_session.scalar(select(ErpInventory).where(ErpInventory.variant_id == blue['id']))
    assert (inventory.qty, inventory.locked_qty) == (7, 2)
    with pytest.raises(HTTPException) as blocked_delete:
        await catalog_client.delete_product(tenant_id=reg['tenant_id'], product_id=pid)
    assert blocked_delete.value.status_code == 409
    blocked_batch = await client.post('/v1/erp/products/batch', headers=headers, json={'action':'delete','ids':[pid]})
    assert blocked_batch.status_code == 409, blocked_batch.text
    before_schema = (await client.get(f'/v1/erp/products/{pid}', headers=headers)).json()
    old_options = {v['id']:v['options'] for v in before_schema['variants']}
    schema_change = await client.post(f'/v1/erp/products/{pid}/variant-schema', headers=headers, json={
        'option_names':['Color','Size','Pack'],'expected_option_names':['Color','Size'],'expected_options':old_options,
        'options':{vid:{**options,'Pack':'One'} for vid,options in old_options.items()}})
    assert schema_change.status_code == 409, schema_change.text
    response=await client.post(f'/v1/shop/orders/{oid}/cancel',headers=buyer_headers)
    assert response.status_code==200,response.text
    released=await catalog_client.variant(tenant_id=reg['tenant_id'],variant_id=blue['id'])
    assert released['stock']==7 and released['reserved_stock']==0
    assert await dispatch_pending_stock_adjustments() == 1
    await db_session.refresh(inventory)
    assert (inventory.qty, inventory.locked_qty) == (7, 0)
    # All variants disabled never resurrect stale SPU inventory as a simple item.
    for v in [red,blue]:
        response=await client.put(f"/v1/erp/products/{pid}/variants/{v['id']}",headers=headers,json={'active':False})
        assert response.status_code==200,response.text
    p=await db_session.get(Product,pid);p.stock=99;await db_session.commit()
    public=(await client.get(detail_url)).json()
    assert public['has_variants'] is True and public['stock']==0 and public['in_stock'] is False
    blocked=await client.post('/v1/shop/orders',headers=buyer_headers,json={'shop':'sku-merchant','product_id':pid,'qty':1,'address':ADDR})
    assert blocked.status_code in (400,404,409,422),blocked.text


async def test_sku_single_row_integrity_and_stock_guard(client,db_session):
    reg,headers,category_id=await _merchant(client,db_session)
    response=await client.post('/v1/erp/products',headers=headers,json={'name':'Shirt','price_cents':1000,'category_id':category_id,'active':False})
    pid=response.json()['id']
    url=f'/v1/erp/products/{pid}/variants'
    response=await client.post(url,headers=headers,json={'sku':'shirt-red','options':{'Color':'Red'},'stock':3})
    assert response.status_code==200,response.text
    vid=response.json()['id']
    for payload in [{'sku':'SHIRT-RED','options':{'Color':'Blue'}},{'sku':'different','options':{'Color':'red'}}]:
        r=await client.post(url,headers=headers,json=payload);assert r.status_code==409,r.text
    for options in [{'Size':'M'},{'Color':''},{'Color':['Red']}]:
        r=await client.post(url,headers=headers,json={'sku':'new','options':options});assert r.status_code==422,r.text
    r=await client.put(url+'/'+vid,headers=headers,json={'stock':9,'price_cents':2000});assert r.status_code==409,r.text
    row=await db_session.get(ProductVariant,vid);assert row.stock==3 and row.price_cents==0
    r=await client.put(f'/v1/erp/products/{pid}',headers=headers,json={'option_names':['Size']});assert r.status_code==409,r.text
    other,other_headers=await _register(client,'other-sku@example.com','Other merchant')
    r=await client.post(f'/v1/erp/variants/{vid}/image',headers=other_headers,files={'file':('bad.png',PNG,'image/png')});assert r.status_code==404,r.text


async def test_fulfillment_consumes_reservation_once(client, db_session, monkeypatch):
    from thor_platform import db as db_mod
    from thor_platform.db_bindings import ERP
    from thor.platform.infra.service_client import catalog_client
    from MAPstore.services.shop_erp.stock_ops import atomic_adjust_stock
    from MAPstore.services.shop_erp.inventory_internal_api import adjust_inventory, InventoryAdjustIn
    from MAPstore.backend.domain.erp_models import ErpInventory
    reg, headers, category_id = await _merchant(client, db_session)
    created = await client.post('/v1/erp/products', headers=headers, json={
        'name': 'Fulfillment fixture', 'price_cents': 1000, 'category_id': category_id, 'stock': 5, 'active': False})
    pid = created.json()['id']; tid = reg['tenant_id']
    lines = [{'product_id': pid, 'variant_id': '', 'qty': 2}]
    assert await catalog_client.adjust_stock(lines, tenant_id=tid, idempotency_key='reserve-fixture')
    req = InventoryAdjustIn(tenant_id=tid, order_id='order-fixture', operation_key='checkout', mtype='order',
        lines=[{'product_id':pid,'delta':-2,'line_ref':'order-fixture:checkout:order'}])
    async with db_mod.session_maker(ERP)() as owned:
        await adjust_inventory(req, owned)
        inventory = await owned.scalar(select(ErpInventory).where(ErpInventory.product_id == pid))
        assert (inventory.qty, inventory.locked_qty) == (5, 2)
        warehouse_id = inventory.warehouse_id
        await atomic_adjust_stock(owned, tid, warehouse_id, pid, '', -2, 'fulfill_out', 'fixture', ref_id='fulfill-fixture')
        await owned.commit()
        await owned.refresh(inventory)
        assert (inventory.qty, inventory.locked_qty) == (3, 0)
        await atomic_adjust_stock(owned, tid, warehouse_id, pid, '', -2, 'fulfill_out', 'fixture', ref_id='fulfill-fixture')
        await owned.commit()
    await _catalog_projection(db_mod, tid, pid)
    product = await catalog_client.product(tenant_id=tid, product_id=pid)
    assert (product['stock'], product['reserved_stock']) == (3, 0)
    # A delayed ORDER handoff reads current authority state; it must not deduct again.
    async with db_mod.session_maker(ERP)() as owned:
        await adjust_inventory(req.model_copy(update={'operation_key':'late', 'lines':[
            req.lines[0].model_copy(update={'line_ref':'order-fixture:late:order'})]}), owned)
        inventory = await owned.scalar(select(ErpInventory).where(ErpInventory.product_id == pid))
        assert (inventory.qty, inventory.locked_qty) == (3, 0)

async def test_variant_schema_preserves_identity_rejects_stale_and_duplicates(client, db_session, monkeypatch):
    reg, headers, category = await _merchant(client, db_session)
    created = await client.post('/v1/erp/products', headers=headers, json={'name':'Schema fixture','price_cents':1000,'category_id':category,'option_names':['Edition'],'active':False})
    pid = created.json()['id']
    v = await client.post(f'/v1/erp/products/{pid}/variants', headers=headers, json={'sku':'SCHEMA-01','options':{'Edition':'Standard'},'stock':7,'weight_g':250,'price_cents':1700,'image_url':'/image.png','barcode':'TEST-BARCODE-001'})
    vid = v.json()['id']
    url = f'/v1/erp/products/{pid}/variant-schema'
    body = {'option_names':['颜色','尺码'],'expected_option_names':['Edition'],'expected_options':{vid:{'Edition':'Standard'}},'options':{vid:{'颜色':'黑色','尺码':'M'}}}
    r = await client.post(url, headers=headers, json=body)
    assert r.status_code == 200, r.text
    d = (await client.get(f'/v1/erp/products/{pid}', headers=headers)).json()
    row = d['variants'][0]
    assert (row['id'], row['sku'], row['stock'], row['price_cents'], row['weight_g'], row['image_url']) == (vid,'SCHEMA-01',7,1700,250,'/image.png')
    assert row['barcode'] == 'TEST-BARCODE-001'
    assert row['options'] == {'颜色':'黑色','尺码':'M'} and not d['product']['active']
    assert (await client.post(url, headers=headers, json=body)).status_code == 409
    # Add a second real combination, then prevent collapsing two SKU identities.
    r = await client.post(f'/v1/erp/products/{pid}/variants', headers=headers, json={'sku':'SCHEMA-02','options':{'颜色':'白色','尺码':'L'},'stock':3})
    second = r.json()['id']
    expected = {vid:row['options'], second:{'颜色':'白色','尺码':'L'}}
    body = {'option_names':['颜色'],'expected_option_names':['颜色','尺码'],'expected_options':expected,'options':{vid:{'颜色':'黑色'},second:{'颜色':'黑色'}}}
    assert (await client.post(url, headers=headers, json=body)).status_code == 409
    body['options'] = {vid:{'颜色':'黑色'}}
    assert (await client.post(url, headers=headers, json=body)).status_code == 422
    _, other = await _register(client, 'other-schema@example.com', 'Other')
    assert (await client.post(url, headers=other, json=body)).status_code == 404
    d = (await client.get(f'/v1/erp/products/{pid}', headers=headers)).json()
    assert d['product']['option_names'] == ['颜色','尺码']
