"""Conversation desk acceptance across real HTTP routing and isolated domain databases."""
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from thor.domain.models import TenantMember, User
from MAPstore.backend.domain.support_models import SupportMessage, SupportReadState, SupportTicket


async def account(client, db, name, platform=False):
    credentials = {'email': f'{name}@example.com', 'password': 'Str0ng!Passw0rd'}
    response = await client.post('/v1/auth/register', json={**credentials, 'tenant_name': name})
    assert response.status_code in (200, 201),response.text
    user = await db.scalar(select(User).where(User.email == credentials['email']))
    member = await db.scalar(select(TenantMember).where(TenantMember.user_id == user.id))
    if platform:
        user.is_platform_admin = True
        await db.commit()
    login = await client.post('/v1/auth/login', json=credentials)
    return user.id, member.tenant_id, {'Authorization': 'Bearer ' + login.json()['access_token']}


async def seed(db, buyer, merchant, subject='Delivery question', count=1):
    now = datetime(2026,9,8,9)
    ticket = SupportTicket(tenant_id=buyer[1], seller_tenant_id=merchant[1], user_id=buyer[0], subject=subject,
                           order_no='MAP-12345', status='open', priority='normal', message_count=count,
                           created_at=now, last_reply_at=now, updated_at=now)
    db.add(ticket);await db.flush()
    messages=[]
    for i in range(count):
        message=SupportMessage(ticket_id=ticket.id, tenant_id=ticket.tenant_id, author_kind='customer',
                               user_id=buyer[0], body=f'Buyer message {i}', created_at=now+timedelta(seconds=i))
        db.add(message);messages.append(message)
    await db.commit()
    return ticket,messages


async def test_merchant_scope_cannot_become_platform_or_read_other_shop(client,db_session):
    buyer=await account(client,db_session,'buyer-scope')
    seller=await account(client,db_session,'seller-scope')
    stranger=await account(client,db_session,'stranger-scope')
    ticket,_=await seed(db_session,buyer,seller)
    response=await client.get('/v1/support/desk/tickets',headers=seller[2])
    assert response.status_code==200,response.text
    data=response.json();assert data['total']==1 and data['tickets'][0]['unread_count']==1
    assert data['tickets'][0]['last_message']=='Buyer message 0'
    assert (await client.get('/v1/support/desk/tickets',headers=buyer[2])).json()['total']==0
    assert (await client.get('/v1/support/desk/tickets?scope=platform',headers=seller[2])).status_code==403
    assert (await client.get(f'/v1/support/desk/tickets/{ticket.id}',headers=stranger[2])).status_code==404
    assert (await client.post(f'/v1/support/desk/tickets/{ticket.id}/claim',headers=stranger[2],json={})).status_code==404
    # Buyer still has their own public conversation; seller now legitimately sees it too.
    assert (await client.get(f'/v1/support/tickets/{ticket.id}',headers=buyer[2])).status_code==200
    assert (await client.get(f'/v1/support/tickets/{ticket.id}',headers=seller[2])).status_code==200


async def test_note_is_private_and_reply_is_idempotent_even_after_close(client,db_session,monkeypatch):
    buyer=await account(client,db_session,'buyer-note');seller=await account(client,db_session,'seller-note')
    ticket,_=await seed(db_session,buyer,seller)
    from MAPstore.services.shop_support import api
    notices=[]
    async def notify(*args):notices.append(args)
    monkeypatch.setattr(api,'_notify_reply',notify)
    url=f'/v1/support/desk/tickets/{ticket.id}'
    note={'body':'Supplier cost is confidential', 'kind':'note','client_message_id':'note-idempotency-1234'}
    r=await client.post(url+'/messages',headers=seller[2],json=note)
    assert r.status_code==200,r.text
    assert not notices and r.json()['status']=='open'
    buyer_view=(await client.get(f'/v1/support/tickets/{ticket.id}',headers=buyer[2])).json()
    assert buyer_view['message_count']==1 and len(buyer_view['messages'])==1
    assert 'confidential' not in str(buyer_view)
    internal=(await client.get(url+'/messages',headers=seller[2])).json()['messages']
    assert internal[-1]['author_kind']=='note'
    payload={'body':'We are checking the shipment.', 'kind':'reply','client_message_id':'reply-idempotency-1234'}
    first=await client.post(url+'/messages',headers=seller[2],json=payload)
    second=await client.post(url+'/messages',headers=seller[2],json=payload)
    assert first.status_code==second.status_code==200
    assert first.json()['message']['id']==second.json()['message']['id']
    assert second.json()['replayed'] and len(notices)==1
    assert (await client.post(url+'/messages',headers=seller[2],json={**payload,'body':'Changed'})).status_code==409
    assert (await client.post(url+'/status',headers=seller[2],json={'status':'closed'})).status_code==200
    assert (await client.post(url+'/messages',headers=seller[2],json=payload)).json()['replayed']
    assert (await client.post(url+'/messages',headers=seller[2],json={**payload,'client_message_id':'new-message-after-closed'})).status_code==409
    assert (await client.post(url+'/status',headers=seller[2],json={'status':'open'})).status_code==200


async def test_read_cursor_does_not_ack_future_or_other_tickets(client,db_session):
    buyer=await account(client,db_session,'buyer-read');seller=await account(client,db_session,'seller-read')
    ticket,messages=await seed(db_session,buyer,seller,count=3)
    other,other_messages=await seed(db_session,buyer,seller,subject='Other')
    url=f'/v1/support/desk/tickets/{ticket.id}'
    assert (await client.post(url+'/read',headers=seller[2],json={'message_id':other_messages[0].id})).status_code==404
    assert (await client.post(url+'/read',headers=seller[2],json={'message_id':messages[1].id})).status_code==200
    listed=(await client.get('/v1/support/desk/tickets?queue=unread',headers=seller[2])).json()
    row=next(t for t in listed['tickets'] if t['id']==ticket.id);assert row['unread_count']==1
    # A stale tab may send an older cursor; it must not move the marker backwards.
    assert (await client.post(url+'/read',headers=seller[2],json={'message_id':messages[0].id})).status_code==200
    listed=(await client.get('/v1/support/desk/tickets',headers=seller[2])).json()
    assert next(t for t in listed['tickets'] if t['id']==ticket.id)['unread_count']==1
    assert (await client.post(url+'/read',headers=seller[2],json={'message_id':messages[2].id})).status_code==200
    assert (await client.get('/v1/support/desk/tickets?queue=unread',headers=seller[2])).json()['total']==1


async def test_claim_conflict_and_platform_release(client,db_session):
    buyer=await account(client,db_session,'buyer-claim');seller=await account(client,db_session,'seller-claim')
    platform=await account(client,db_session,'platform-claim',platform=True)
    ticket,_=await seed(db_session,buyer,seller)
    url=f'/v1/support/desk/tickets/{ticket.id}'
    assert (await client.post(url+'/claim',headers=seller[2],json={})).status_code==200
    assert (await client.post(url+'/claim?scope=platform',headers=platform[2],json={})).status_code==409
    assert (await client.post(url+'/messages?scope=platform',headers=platform[2],json={'body':'collision','kind':'reply','client_message_id':'collision-message-key'})).status_code==409
    assert (await client.post(url+'/release?scope=platform',headers=platform[2],json={})).status_code==200
    assert (await client.get('/v1/support/desk/tickets?queue=unassigned',headers=seller[2])).json()['total']==1


async def test_history_search_and_priority(client,db_session):
    buyer=await account(client,db_session,'buyer-history');seller=await account(client,db_session,'seller-history')
    ticket,messages=await seed(db_session,buyer,seller,count=65)
    url=f'/v1/support/desk/tickets/{ticket.id}'
    first=(await client.get(url+'/messages',headers=seller[2])).json()
    assert len(first['messages'])==50 and first['messages'][-1]['body']=='Buyer message 64'
    second=(await client.get(url+'/messages?before='+first['next_cursor'],headers=seller[2])).json()
    assert len(second['messages'])==15 and not second['has_more']
    assert len({row['id'] for row in first['messages']+second['messages']})==65
    incremental=(await client.get(url+'/messages?after='+messages[50].id,headers=seller[2])).json()
    assert len(incremental['messages'])==14 and incremental['messages'][0]['body']=='Buyer message 51'
    assert (await client.get(url+'/messages?before='+messages[1].id+'&after='+messages[0].id,headers=seller[2])).status_code==400
    assert (await client.get('/v1/support/desk/tickets?q=MAP-12345',headers=seller[2])).json()['total']==1
    assert (await client.get('/v1/support/desk/tickets?q=%25',headers=seller[2])).json()['total']==0
    assert (await client.post(url+'/priority',headers=seller[2],json={'priority':'urgent'})).status_code==200
    assert (await client.get(url,headers=seller[2])).json()['priority']=='urgent'
    assert (await client.post(url+'/messages',headers=seller[2],json={'body':'   ','kind':'reply','client_message_id':'blank-message-key1'})).status_code==422


async def test_order_owner_routes_buyer_ticket_to_seller(client,db_session):
    from MAPstore.backend.domain.commerce_order_models import Order
    buyer=await account(client,db_session,'buyer-order');seller=await account(client,db_session,'seller-order')
    order=Order(tenant_id=buyer[1],seller_tenant_id=seller[1],user_id=buyer[0],order_no='DESK-ORDER-001',status='paid',currency='EUR',total_cents=1200)
    db_session.add(order);await db_session.commit()
    created=await client.post('/v1/support/tickets',headers=buyer[2],json={'subject':'Where is my order?','body':'Please check','order_id':order.id})
    assert created.status_code==200,created.text
    tid=created.json()['id']
    detail=await client.get('/v1/support/desk/tickets/'+tid,headers=seller[2])
    assert detail.status_code==200,detail.text
    assert detail.json()['order']=={'id':order.id,'order_no':'DESK-ORDER-001','status':'paid','currency':'EUR','total_cents':1200}
    assert detail.json()['seller_tenant_id']==seller[1]
