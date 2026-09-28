"""Buyer-only conversations. Admin status never widens customer visibility."""
import hashlib
import uuid
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select, func, and_, or_, text
from MAPstore.runtime.auth import AuthContext, get_auth
from MAPstore.backend.domain.support_models import SupportTicket, SupportMessage, SupportReadState
from MAPstore.services.shop_support import api as legacy
from MAPstore.services.shop_support import support_flow as flow
from MAPstore.runtime.commerce_authority_client import commerce_authority_client as platform_client
from MAPstore.runtime.catalog_client import CommerceCatalogClient as CatalogClient, catalog_client
from MAPstore.runtime.order_client import order_client
router = APIRouter(prefix='/v1/support/buyer', tags=['buyer-conversations'])
PUBLIC = ('customer', 'agent')

class SendIn(BaseModel):
    body: str = Field(min_length=1, max_length=10000)
    client_message_id: str = Field(min_length=16, max_length=64, pattern=r'^[a-zA-Z0-9_-]+$')
    @field_validator('body')
    @classmethod
    def nonempty(cls, v):
        if not v.strip(): raise ValueError('message cannot be blank')
        return v.strip()

class StartIn(SendIn):
    channel: str = Field('platform', pattern='^(platform|merchant)$')
    product_id: str = Field('', max_length=36)
    order_id: str = Field('', max_length=36)
    timezone: str = Field('UTC', max_length=64)

class ReadIn(BaseModel):
    message_id: str = Field(min_length=1, max_length=36)


def own(auth):
    return (SupportTicket.tenant_id == auth.tenant_id, SupportTicket.user_id == auth.user_id)

async def owned(db, auth, ticket_id, lock=False):
    q=select(SupportTicket).where(*own(auth), SupportTicket.id==ticket_id)
    row=await db.scalar(q.with_for_update() if lock else q)
    if not row: raise HTTPException(404,'conversation not found')
    return row


def public_row(t):
    context={k:v for k,v in (t.buyer_context or {}).items() if k!='request_hash'}
    return {'id':t.id,'subject':t.subject,'status':t.status,'order_no':t.order_no,
            'context':context or {'channel':'merchant' if t.order_id else 'platform'},
            'updated_at':t.updated_at.isoformat()}


def unread(auth):
    read_time=select(SupportReadState.read_at).where(SupportReadState.ticket_id==SupportTicket.id,SupportReadState.tenant_id==auth.tenant_id,SupportReadState.user_id==auth.user_id).correlate(SupportTicket).scalar_subquery()
    read_id=select(SupportReadState.message_id).where(SupportReadState.ticket_id==SupportTicket.id,SupportReadState.tenant_id==auth.tenant_id,SupportReadState.user_id==auth.user_id).correlate(SupportTicket).scalar_subquery()
    return select(func.count(SupportMessage.id)).where(SupportMessage.ticket_id==SupportTicket.id,SupportMessage.author_kind=='agent',or_(read_time.is_(None),SupportMessage.created_at>read_time,and_(SupportMessage.created_at==read_time,SupportMessage.id>read_id))).correlate(SupportTicket).scalar_subquery()

@router.get('/tickets')
async def tickets(limit:int=Query(30,ge=1,le=100),offset:int=Query(0,ge=0),auth:AuthContext=Depends(get_auth),db=Depends(legacy.get_db)):
    preview=select(SupportMessage.body).where(SupportMessage.ticket_id==SupportTicket.id,SupportMessage.author_kind.in_(PUBLIC)).order_by(SupportMessage.created_at.desc(),SupportMessage.id.desc()).limit(1).correlate(SupportTicket).scalar_subquery()
    rows=(await db.execute(select(SupportTicket,unread(auth),preview).where(*own(auth)).order_by(SupportTicket.updated_at.desc(),SupportTicket.id.desc()).limit(limit).offset(offset))).all()
    total=await db.scalar(select(func.count()).select_from(SupportTicket).where(*own(auth)))
    count=await db.scalar(select(func.coalesce(func.sum(unread(auth)),0)).select_from(SupportTicket).where(*own(auth)))
    return {'tickets':[{**public_row(t),'unread_count':n,'preview':(p or '')[:160]} for t,n,p in rows],'total':total,'unread_count':count}

@router.get('/destination')
async def destination(channel:str=Query('platform',pattern='^(platform|merchant)$'),product_id:str=Query('',max_length=36),order_id:str=Query('',max_length=36),auth:AuthContext=Depends(get_auth),db=Depends(legacy.get_db)):
    context=SupportTicket.buyer_context
    q=select(SupportTicket).where(*own(auth),context['channel'].as_string()==channel)
    if channel=='merchant':
        if bool(product_id)==bool(order_id):raise HTTPException(400,'choose a product or order')
        q=q.where(context['product_id'].as_string()==product_id) if product_id else q.where(SupportTicket.order_id==order_id)
    else:
        if product_id or order_id:raise HTTPException(400,'invalid platform context')
    ticket=await db.scalar(q.order_by(SupportTicket.updated_at.desc()).limit(1))
    return {'ticket':public_row(ticket) if ticket else None}

@router.post('/tickets')
async def start(req:StartIn,auth:AuthContext=Depends(get_auth),db=Depends(legacy.get_db)):
    # Lock by buyer on PostgreSQL: concurrent retries and quota checks serialize.
    if db.bind.dialect.name=='postgresql':
        key=int.from_bytes(hashlib.sha256((auth.tenant_id+auth.user_id).encode()).digest()[:8],'big',signed=True)
        await db.execute(text('SELECT pg_advisory_xact_lock(:key)'),{'key':key})
    ticket_id=str(uuid.uuid5(uuid.NAMESPACE_URL,':'.join((auth.tenant_id,auth.user_id,req.client_message_id))))
    existing=await db.scalar(select(SupportTicket).where(*own(auth),SupportTicket.id==ticket_id))
    fingerprint=hashlib.sha256((req.channel+'\0'+req.product_id+'\0'+req.order_id+'\0'+req.body).encode()).hexdigest()
    if existing:
        if (existing.buyer_context or {}).get('request_hash')!=fingerprint:raise HTTPException(409,'request already used for different content')
        return public_row(existing)
    if req.product_id and req.order_id:raise HTTPException(400,'choose one conversation context')
    context={'channel':req.channel,'request_hash':fingerprint}
    order=None
    if req.channel=='platform':
        if req.product_id or req.order_id:raise HTTPException(400,'platform conversation must not route to a merchant')
        seller=await platform_client.platform_tenant_id(db)
        subject='Platform support'
    elif req.order_id:
        order=await order_client.order_brief_for_user(req.order_id,auth.tenant_id,auth.user_id,db=db)
        if not order:raise HTTPException(404,'order not found')
        seller=order.get('seller_tenant_id') or order['tenant_id']
        context.update(order_id=order['id'],order_no=order['order_no'])
        subject='Order #'+order['order_no']
    elif req.product_id:
        product=(await catalog_client.products_brief([req.product_id],db=db)).get(req.product_id)
        if not product or not getattr(product,'active',False):raise HTTPException(404,'product not available')
        seller=product.tenant_id
        context.update(product_id=product.id,product_name=product.name)
        subject=product.name[:255]
    else:raise HTTPException(400,'merchant conversation requires a product or order')
    if req.channel=='merchant':
        shop=await platform_client.seller_shop_by_tenant(seller,db=db)
        if not shop.get('exists') or (not order and shop.get('status')!='active'):raise HTTPException(404,'shop not available')
        context.update(shop_name=shop['store_name'],shop_slug=shop['store_slug'])
    count=await db.scalar(select(func.count()).select_from(SupportTicket).where(*own(auth),SupportTicket.status.in_(flow.ACTIVE_STATUSES)))
    if count>=legacy.MAX_OPEN_PER_USER:raise HTTPException(429,'too many open conversations')
    person=await platform_client.user_brief(auth.user_id,db=db);now=legacy._now()
    ticket=SupportTicket(id=ticket_id,tenant_id=auth.tenant_id,user_id=auth.user_id,seller_tenant_id=seller,
        buyer_context=context,order_id=(order or {}).get('id'),order_no=(order or {}).get('order_no',''),
        customer_name=(person.get('display_name') or '')[:128],guest_email=person.get('email') or '',
        subject=subject,priority='normal',timezone=legacy._norm_timezone(req.timezone),status=flow.OPEN,
        created_at=now,updated_at=now,last_reply_at=now,sla_due_at=flow.sla_due_at(now,'normal'))
    db.add(ticket);await db.flush()
    message=await legacy._append(db,ticket,req.body,by_agent=False,user_id=auth.user_id)
    message.client_message_id=req.client_message_id
    await db.commit()
    await legacy._notify_reply(db,ticket,False,req.body)
    return public_row(ticket)

@router.get('/tickets/{ticket_id}')
async def detail(ticket_id:str,auth:AuthContext=Depends(get_auth),db=Depends(legacy.get_db)):
    return public_row(await owned(db,auth,ticket_id))

@router.get('/tickets/{ticket_id}/messages')
async def messages(ticket_id:str,before:str=Query('',max_length=36),after:str=Query('',max_length=36),auth:AuthContext=Depends(get_auth),db=Depends(legacy.get_db)):
    await owned(db,auth,ticket_id)
    if before and after:raise HTTPException(400,'choose one cursor')
    q=select(SupportMessage).where(SupportMessage.ticket_id==ticket_id,SupportMessage.author_kind.in_(PUBLIC))
    if before or after:
        cursor=await db.scalar(q.where(SupportMessage.id==(before or after)))
        if not cursor:raise HTTPException(404,'message not found')
        cond=or_(SupportMessage.created_at>cursor.created_at,and_(SupportMessage.created_at==cursor.created_at,SupportMessage.id>cursor.id)) if after else or_(SupportMessage.created_at<cursor.created_at,and_(SupportMessage.created_at==cursor.created_at,SupportMessage.id<cursor.id))
        q=q.where(cond)
    order=(SupportMessage.created_at.asc(),SupportMessage.id.asc()) if after else (SupportMessage.created_at.desc(),SupportMessage.id.desc())
    rows=(await db.scalars(q.order_by(*order).limit(51))).all()
    return {'messages':[legacy._message_json(m) for m in (rows[:50] if after else reversed(rows[:50]))],'has_more':len(rows)>50}

@router.post('/tickets/{ticket_id}/messages')
async def send(ticket_id:str,req:SendIn,auth:AuthContext=Depends(get_auth),db=Depends(legacy.get_db)):
    ticket=await owned(db,auth,ticket_id,lock=True)
    previous=await db.scalar(select(SupportMessage).where(SupportMessage.ticket_id==ticket_id,SupportMessage.client_message_id==req.client_message_id))
    if previous:
        if previous.user_id!=auth.user_id or previous.author_kind!='customer' or previous.body!=req.body:raise HTTPException(409,'message key conflict')
        return legacy._message_json(previous)
    # Continuing a buyer conversation reopens it; no hidden discard behind a closed state.
    ticket.status=flow.OPEN;ticket.closed_at=None
    row=await legacy._append(db,ticket,req.body,by_agent=False,user_id=auth.user_id)
    row.client_message_id=req.client_message_id
    await db.commit();await legacy._notify_reply(db,ticket,False,req.body)
    return legacy._message_json(row)

@router.post('/tickets/{ticket_id}/read')
async def read(ticket_id:str,req:ReadIn,auth:AuthContext=Depends(get_auth),db=Depends(legacy.get_db)):
    await owned(db,auth,ticket_id,lock=True)
    msg=await db.scalar(select(SupportMessage).where(SupportMessage.ticket_id==ticket_id,SupportMessage.id==req.message_id,SupportMessage.author_kind.in_(PUBLIC)))
    if not msg:raise HTTPException(404,'message not found')
    key={'tenant_id':auth.tenant_id,'user_id':auth.user_id,'ticket_id':ticket_id}
    state=await db.get(SupportReadState,key)
    if not state:db.add(SupportReadState(**key,read_at=msg.created_at,message_id=msg.id))
    elif (msg.created_at,msg.id)>(state.read_at,state.message_id):state.read_at=msg.created_at;state.message_id=msg.id
    await db.commit();return {'ok':True}
