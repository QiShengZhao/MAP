"""Real PostgreSQL: additive migration, buyer/seller RLS and same-message races."""
import asyncio
import os
import uuid
from contextlib import asynccontextmanager
from datetime import datetime

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from MAPstore.backend.domain.support_models import SupportMessage, SupportTicket
from MAPstore.runtime.auth import AuthContext
from MAPstore.services.shop_support import desk_api
from MAPstore.services.shop_support.schema import upgrade_support_schema, verify_support_schema


@pytest.fixture
async def support_pg():
    url=os.environ.get('SUPPORT_DESK_TEST_URL')
    if not url:
        pytest.skip('set SUPPORT_DESK_TEST_URL to an isolated local PostgreSQL')
    if '127.0.0.1' not in url and 'localhost' not in url:
        raise ValueError('this fixture only accepts a local disposable PostgreSQL')
    engine=create_async_engine(url)
    schema='support_desk_test_'+uuid.uuid4().hex
    async with engine.begin() as conn:
        await conn.execute(text(f'CREATE SCHEMA {schema}'))
        await conn.execute(text(f'SET search_path TO {schema}'))
        exists=await conn.scalar(text("SELECT 1 FROM pg_roles WHERE rolname='support_runtime'"))
        if not exists:
            await conn.execute(text('CREATE ROLE support_runtime NOLOGIN NOSUPERUSER NOBYPASSRLS'))
        await conn.execute(text(f'GRANT USAGE ON SCHEMA {schema} TO support_runtime'))
        await conn.run_sync(lambda c:SupportTicket.__table__.create(c))
        await conn.run_sync(lambda c:SupportMessage.__table__.create(c))
        # Exercise upgrade from the actual old column set, then replay it.
        for column in ('seller_tenant_id','order_no','customer_name','buyer_context'):
            await conn.execute(text(f'ALTER TABLE support_tickets DROP COLUMN {column} CASCADE'))
        await conn.execute(text('ALTER TABLE support_messages DROP COLUMN client_message_id CASCADE'))
        await conn.run_sync(upgrade_support_schema)
        await conn.run_sync(upgrade_support_schema)
        assert (await conn.run_sync(verify_support_schema))['verified']
        async with AsyncSession(bind=conn,expire_on_commit=False) as db:
            ticket=SupportTicket(id='ticket-one',tenant_id='buyer-tenant',seller_tenant_id='seller-tenant',user_id='buyer',subject='PG test',status='open',priority='normal',message_count=1)
            db.add(ticket)
            db.add(SupportMessage(id='buyer-message',tenant_id='buyer-tenant',ticket_id='ticket-one',author_kind='customer',body='Question',created_at=datetime(2026,9,8)))
            await db.flush()
    @asynccontextmanager
    async def session(tenant='seller-tenant'):
        async with engine.connect() as conn:
            await conn.execute(text(f'SET search_path TO {schema}'))
            await conn.execute(text('SET ROLE support_runtime'))
            await conn.execute(text("SELECT set_config('app.tenant_id', :tid, false)"),{'tid':tenant})
            await conn.execute(text("SELECT set_config('app.is_service', 'false', false)"))
            await conn.commit()
            try:
                async with AsyncSession(bind=conn,expire_on_commit=False) as db:
                    yield db
            finally:
                await conn.rollback()
                await conn.execute(text('RESET ROLE'))
                await conn.execute(text('RESET app.tenant_id'))
                await conn.execute(text('RESET app.is_service'))
                await conn.commit()
    try:
        yield session
    finally:
        async with engine.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA {schema} CASCADE'))
        await engine.dispose()


async def test_dual_tenant_rls_and_read_cursor(support_pg):
    for tenant,expected in [('buyer-tenant',1),('seller-tenant',1),('unrelated-tenant',0)]:
        async with support_pg(tenant) as db:
            assert await db.scalar(text('SELECT count(*) FROM support_tickets'))==expected
            assert await db.scalar(text('SELECT count(*) FROM support_messages'))==expected
    auth=AuthContext(user_id='operator',tenant_id='seller-tenant',role='admin')
    async with support_pg() as db:
        result=await desk_api.tickets(scope='store',status='',queue='unread',q='',sort='recent',limit=30,offset=0,auth=auth,db=db)
        assert result['total']==1 and result['tickets'][0]['unread_count']==1
        await desk_api.mark_read('ticket-one',desk_api.ReadIn(message_id='buyer-message'),scope='store',auth=auth,db=db)
    async with support_pg() as db:
        result=await desk_api.tickets(scope='store',status='',queue='unread',q='',sort='recent',limit=30,offset=0,auth=auth,db=db)
        assert result['total']==0


async def test_same_message_concurrently_persists_once(support_pg,monkeypatch):
    notices=[]
    async def person(*args,**kwargs):return {'id':'operator','display_name':'Support'}
    async def notify(*args,**kwargs):notices.append(1)
    monkeypatch.setattr(desk_api.platform_client,'user_brief',person)
    monkeypatch.setattr(desk_api.legacy,'_notify_reply',notify)
    auth=AuthContext(user_id='operator',tenant_id='seller-tenant',role='admin')
    req=desk_api.SendIn(body='Confirmed answer',kind='reply',client_message_id='postgres-replay-key-1')
    async def send_once():
        async with support_pg() as db:return await desk_api.send('ticket-one',req,scope='store',auth=auth,db=db)
    a,b=await asyncio.gather(send_once(),send_once())
    assert a['message']['id']==b['message']['id']
    assert sorted([a['replayed'],b['replayed']])==[False,True]
    assert notices==[1]
    async with support_pg() as db:
        assert await db.scalar(text('SELECT count(*) FROM support_messages'))==2
        assert await db.scalar(text('SELECT message_count FROM support_tickets'))==2

async def test_buyer_concurrent_start_and_send(support_pg,monkeypatch):
    from MAPstore.services.shop_support import buyer_api
    notices=[]
    async def person(*a,**kw):return {'display_name':'Buyer','email':'buyer@example.com'}
    async def platform(*a,**kw):return 'platform-tenant'
    async def notify(*a,**kw):notices.append(a)
    monkeypatch.setattr(buyer_api.platform_client,'user_brief',person)
    monkeypatch.setattr(buyer_api.platform_client,'platform_tenant_id',platform)
    monkeypatch.setattr(buyer_api.legacy,'_notify_reply',notify)
    auth=AuthContext(user_id='buyer',tenant_id='buyer-tenant',role='owner')
    req=buyer_api.StartIn(body='A new conversation',client_message_id='concurrent-buyer-start-1')
    async def start():
        async with support_pg('buyer-tenant') as db:return await buyer_api.start(req,auth=auth,db=db)
    first,second=await asyncio.gather(start(),start())
    assert first['id']==second['id'] and len(notices)==1
    async def send():
        async with support_pg('buyer-tenant') as db:return await buyer_api.send(first['id'],buyer_api.SendIn(body='A new message',client_message_id='concurrent-buyer-send-1'),auth=auth,db=db)
    first_message,second_message=await asyncio.gather(send(),send())
    assert first_message['id']==second_message['id'] and len(notices)==2
