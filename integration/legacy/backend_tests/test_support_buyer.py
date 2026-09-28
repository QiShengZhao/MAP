"""Buyer-to-desk HTTP acceptance, not a privileged management API in disguise."""
from types import SimpleNamespace
from datetime import datetime, timedelta
import pytest
from sqlalchemy import select
from test_support_desk import account,seed
from MAPstore.backend.domain.support_models import SupportTicket,SupportMessage
from MAPstore.services.shop_support import buyer_api,api

async def test_buyer_platform_start_retry_and_private_context(client,db_session,monkeypatch):
    buyer=await account(client,db_session,'buyer-new')
    notices=[]
    async def notify(*a):notices.append(a)
    monkeypatch.setattr(api,'_notify_reply',notify)
    data={'body':'Please help with my account','client_message_id':'start-platform-unique-1','channel':'platform'}
    first=await client.post('/v1/support/buyer/tickets',headers=buyer[2],json=data)
    assert first.status_code==200,first.text
    destination=await client.get('/v1/support/buyer/destination?channel=platform',headers=buyer[2]);assert destination.json()['ticket']['id']==first.json()['id']
    row=first.json();assert row['context']['channel']=='platform' and 'request_hash' not in row['context']
    replay=await client.post('/v1/support/buyer/tickets',headers=buyer[2],json=data)
    assert replay.json()['id']==row['id'] and len(notices)==1
    assert (await client.post('/v1/support/buyer/tickets',headers=buyer[2],json={**data,'body':'changed'})).status_code==409
    stored=await db_session.get(SupportTicket,row['id']);assert stored.seller_tenant_id!=buyer[1]
    blank=await client.post('/v1/support/buyer/tickets',headers=buyer[2],json={**data,'body':' '});assert blank.status_code==422

async def test_buyer_admin_cannot_read_other_people_or_internal_messages(client,db_session):
    buyer=await account(client,db_session,'buyer-isolated');seller=await account(client,db_session,'seller-isolated');admin=await account(client,db_session,'padm-isolated',platform=True)
    ticket,_=await seed(db_session,buyer,seller)
    note=SupportMessage(tenant_id=buyer[1],ticket_id=ticket.id,author_kind='note',body='PRIVATE');db_session.add(note);await db_session.commit()
    url=f'/v1/support/buyer/tickets/{ticket.id}'
    for person in [seller,admin]:
        assert (await client.get('/v1/support/buyer/tickets',headers=person[2])).json()['total']==0
        assert (await client.get(url,headers=person[2])).status_code==404
        assert (await client.post(url+'/messages',headers=person[2],json={'body':'unauthorized','client_message_id':'no-access-id-123456'})).status_code==404
    messages=await client.get(url+'/messages',headers=buyer[2]);assert 'PRIVATE' not in messages.text
    assert (await client.get(url+'/messages?after='+note.id,headers=buyer[2])).status_code==404
    assert (await client.post(url+'/read',headers=buyer[2],json={'message_id':note.id})).status_code==404

async def test_buyer_seller_reply_unread_read_retry_and_reopen(client,db_session,monkeypatch):
    buyer=await account(client,db_session,'buyer-loop');seller=await account(client,db_session,'seller-loop');ticket,_=await seed(db_session,buyer,seller)
    async def notify(*a):pass
    monkeypatch.setattr(api,'_notify_reply',notify)
    desk=f'/v1/support/desk/tickets/{ticket.id}'
    reply=await client.post(desk+'/messages',headers=seller[2],json={'body':'We can help','kind':'reply','client_message_id':'seller-reply-id-1234'})
    assert reply.status_code==200,reply.text
    listed=(await client.get('/v1/support/buyer/tickets',headers=buyer[2])).json();assert listed['unread_count']==1
    url=f'/v1/support/buyer/tickets/{ticket.id}'
    assert (await client.post(url+'/read',headers=buyer[2],json={'message_id':reply.json()['message']['id']})).status_code==200
    assert (await client.get('/v1/support/buyer/tickets',headers=buyer[2])).json()['unread_count']==0
    await client.post(desk+'/status',headers=seller[2],json={'status':'closed'})
    body={'body':'One more question','client_message_id':'buyer-reopen-id-12345'}
    first=await client.post(url+'/messages',headers=buyer[2],json=body);again=await client.post(url+'/messages',headers=buyer[2],json=body)
    assert first.status_code==again.status_code==200 and first.json()['id']==again.json()['id']
    assert (await client.get(url,headers=buyer[2])).json()['status']=='open'
    assert (await client.post(url+'/messages',headers=buyer[2],json={**body,'body':'changed'})).status_code==409

async def test_product_routing_verified_and_unavailable_denied(client,db_session,monkeypatch):
    buyer=await account(client,db_session,'buyer-product');seller=await account(client,db_session,'seller-product')
    async def products(ids,db=None):return {'product-one':SimpleNamespace(id='product-one',tenant_id=seller[1],name='Real catalog item',active=True)}
    async def shop(tid,db=None):assert tid==seller[1];return {'exists':True,'tenant_id':tid,'store_slug':'verified-shop','store_name':'Verified seller','status':'active'}
    monkeypatch.setattr(buyer_api.catalog_client,'products_brief',products);monkeypatch.setattr(buyer_api.platform_client,'seller_shop_by_tenant',shop)
    data={'body':'What size?','client_message_id':'product-start-12345','channel':'merchant','product_id':'product-one'}
    response=await client.post('/v1/support/buyer/tickets',headers=buyer[2],json=data)
    assert response.status_code==200,response.text
    assert response.json()['context']['shop_name']=='Verified seller'
    stored=await db_session.get(SupportTicket,response.json()['id']);assert stored.seller_tenant_id==seller[1]
    assert (await client.get('/v1/support/desk/tickets',headers=seller[2])).json()['total']==1
    assert (await client.post('/v1/support/buyer/tickets',headers=buyer[2],json={**data,'product_id':'missing','client_message_id':'product-start-99999'})).status_code==404
    assert (await client.post('/v1/support/buyer/tickets',headers=buyer[2],json={**data,'product_id':'','order_id':'not-owned','client_message_id':'order-start-9999999'})).status_code==404

async def test_public_message_cursor_pages_and_inbox_pagination(client,db_session):
    buyer=await account(client,db_session,'buyer-pages');seller=await account(client,db_session,'seller-pages');ticket,rows=await seed(db_session,buyer,seller,count=65)
    url=f'/v1/support/buyer/tickets/{ticket.id}/messages'
    last=(await client.get(url,headers=buyer[2])).json();assert len(last['messages'])==50 and last['has_more']
    earlier=(await client.get(url+'?before='+last['messages'][0]['id'],headers=buyer[2])).json();assert len(earlier['messages'])==15 and not earlier['has_more']
    newer=(await client.get(url+'?after='+rows[9].id,headers=buyer[2])).json();assert len(newer['messages'])==50 and newer['has_more']
    assert (await client.get('/v1/support/buyer/tickets?offset=1',headers=buyer[2])).json()['tickets']==[]

async def test_order_conversation_uses_real_owner_rpc(client,db_session):
    from thor.domain.models import SellerShop
    from MAPstore.backend.domain.commerce_order_models import Order
    buyer=await account(client,db_session,'buyer-real-order');seller=await account(client,db_session,'seller-real-order')
    db_session.add(SellerShop(tenant_id=seller[1],store_slug='buyer-test-shop',store_name='Order seller',status='active'))
    order=Order(tenant_id=buyer[1],seller_tenant_id=seller[1],user_id=buyer[0],order_no='BUYER-ORDER-01',status='paid',currency='EUR',total_cents=1200)
    db_session.add(order);await db_session.commit()
    payload={'channel':'merchant','order_id':order.id,'body':'Delivery question','client_message_id':'real-order-start-1234'}
    created=await client.post('/v1/support/buyer/tickets',headers=buyer[2],json=payload)
    assert created.status_code==200,created.text
    assert created.json()['context']['shop_name']=='Order seller'
    assert created.json()['order_no']=='BUYER-ORDER-01'
    target=await client.get('/v1/support/buyer/destination?channel=merchant&order_id='+order.id,headers=buyer[2])
    assert target.json()['ticket']['id']==created.json()['id']
    inbox=await client.get('/v1/support/desk/tickets',headers=seller[2])
    assert any(t['id']==created.json()['id'] for t in inbox.json()['tickets'])
