"""ERP conversation desk: scoped queues, read cursors and private operator notes."""
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import and_, func, or_, select

from MAPstore.runtime.auth import AuthContext, get_auth
from MAPstore.backend.domain.support_models import SupportMessage, SupportReadState, SupportTicket
from MAPstore.services.shop_support import api as legacy
from MAPstore.services.shop_support import support_flow as flow
from MAPstore.core.database import set_service_context
from MAPstore.runtime.commerce_authority_client import commerce_authority_client as platform_client
from MAPstore.runtime.order_client import order_client
router = APIRouter(prefix="/v1/support/desk", tags=["support-desk"])


class SendIn(BaseModel):
    body: str = Field(min_length=1, max_length=10_000)
    client_message_id: str = Field(min_length=16, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    kind: str = Field("reply", pattern="^(reply|note)$")

    @field_validator("body")
    @classmethod
    def nonempty(cls, value):
        if not value.strip():
            raise ValueError("message cannot be blank")
        return value.strip()


class ReadIn(BaseModel):
    message_id: str = Field(min_length=1, max_length=36)


class PriorityIn(BaseModel):
    priority: str = Field(pattern="^(low|normal|high|urgent)$")


async def operator(auth: AuthContext = Depends(get_auth)):
    if not (auth.is_platform_admin or auth.is_admin):
        raise HTTPException(403, "support operator role required")
    return auth


async def _scope(db, auth, scope):
    if scope == "platform":
        if not auth.is_platform_admin:
            raise HTTPException(403, "platform support role required")
        await set_service_context(db)
        return select(SupportTicket)
    if scope != "store":
        raise HTTPException(400, "unknown support scope")
    if auth.is_platform_admin:
        raise HTTPException(403, "platform management accounts must use platform support scope")
    # Legacy unbound tenant inquiries remain available to their tenant operator,
    # but an owner replying to their own buyer ticket never becomes its seller.
    return select(SupportTicket).where(
        or_(SupportTicket.seller_tenant_id == auth.tenant_id,
            and_(SupportTicket.seller_tenant_id == "", SupportTicket.tenant_id == auth.tenant_id)),
        or_(SupportTicket.user_id.is_(None), SupportTicket.user_id != auth.user_id),
    )


async def _ticket(db, auth, scope, ticket_id, lock=False):
    q = (await _scope(db, auth, scope)).where(SupportTicket.id == ticket_id)
    ticket = await db.scalar(q.with_for_update() if lock else q)
    if not ticket:
        raise HTTPException(404, "conversation not found")
    return ticket


def _unread(auth):
    cursor = select(SupportReadState.read_at).where(
        SupportReadState.ticket_id == SupportTicket.id,
        SupportReadState.tenant_id == auth.tenant_id,
        SupportReadState.user_id == auth.user_id).correlate(SupportTicket).scalar_subquery()
    cursor_id = select(SupportReadState.message_id).where(
        SupportReadState.ticket_id == SupportTicket.id,
        SupportReadState.tenant_id == auth.tenant_id,
        SupportReadState.user_id == auth.user_id).correlate(SupportTicket).scalar_subquery()
    return select(func.count(SupportMessage.id)).where(
        SupportMessage.ticket_id == SupportTicket.id,
        SupportMessage.author_kind == "customer",
        or_(cursor.is_(None), SupportMessage.created_at > cursor,
            and_(SupportMessage.created_at == cursor, SupportMessage.id > cursor_id)),
    ).correlate(SupportTicket).scalar_subquery()


@router.get("/tickets")
async def tickets(scope: str = Query("store", pattern="^(store|platform)$"),
                  status: str = Query(""), queue: str = Query("all", pattern="^(all|mine|unassigned|unread)$"),
                  q: str = Query("", max_length=200), sort: str = Query("recent", pattern="^(recent|priority)$"),
                  limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0),
                  auth: AuthContext = Depends(operator), db=Depends(legacy.get_db)):
    base = await _scope(db, auth, scope)
    if q.strip():
        # Escape wildcards so a literal '%' does not accidentally export the queue.
        term = '%' + q.strip().replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'
        base = base.where(or_(SupportTicket.subject.ilike(term, escape='\\'),
                              SupportTicket.customer_name.ilike(term, escape='\\'),
                              SupportTicket.guest_email.ilike(term, escape='\\'),
                              SupportTicket.order_no.ilike(term, escape='\\'),
                              SupportTicket.id.ilike(term, escape='\\')))
    unread = _unread(auth)
    if queue == 'mine':
        base = base.where(SupportTicket.assignee_id == auth.user_id)
    elif queue == 'unassigned':
        base = base.where(SupportTicket.assignee_id.is_(None))
    elif queue == 'unread':
        base = base.where(unread > 0)
    counts = dict((await db.execute(base.with_only_columns(SupportTicket.status, func.count()).group_by(SupportTicket.status))).all())
    counts['all'] = sum(counts.values())
    if status:
        if status not in flow.ALL_STATUSES:
            raise HTTPException(400, "unknown status")
        base = base.where(SupportTicket.status == status)
    total = await db.scalar(select(func.count()).select_from(base.subquery())) or 0
    last_body = select(SupportMessage.body).where(
        SupportMessage.ticket_id == SupportTicket.id).order_by(SupportMessage.created_at.desc(), SupportMessage.id.desc()).limit(1).correlate(SupportTicket).scalar_subquery()
    last_kind = select(SupportMessage.author_kind).where(
        SupportMessage.ticket_id == SupportTicket.id).order_by(SupportMessage.created_at.desc(), SupportMessage.id.desc()).limit(1).correlate(SupportTicket).scalar_subquery()
    result = await db.execute(base.add_columns(unread.label('unread'), last_body.label('preview'), last_kind.label('kind'))
                              .order_by(*legacy._order_by(sort), SupportTicket.id).limit(limit).offset(offset))
    rows = []
    for ticket, unread_count, preview, kind in result:
        item = legacy._ticket_row(ticket)
        item.update(tenant_id=ticket.tenant_id, seller_tenant_id=ticket.seller_tenant_id,
                    customer_name=ticket.customer_name or ticket.guest_email or ('买家 · ' + (ticket.user_id or ticket.id)[:8]),
                    unread_count=unread_count, last_message=(preview or '')[:160], last_author_kind=kind,
                    assigned_to_me=ticket.assignee_id == auth.user_id)
        rows.append(item)
    return dict(tickets=rows, counts=counts, total=total, limit=limit, offset=offset, scope=scope)


@router.get("/tickets/{ticket_id}")
async def detail(ticket_id: str, scope: str = Query("store"),
                 auth: AuthContext = Depends(operator), db=Depends(legacy.get_db)):
    ticket = await _ticket(db, auth, scope, ticket_id)
    result = legacy._ticket_row(ticket)
    result.update(tenant_id=ticket.tenant_id, seller_tenant_id=ticket.seller_tenant_id,
                  assigned_to_me=ticket.assignee_id == auth.user_id,
                  customer={'name': ticket.customer_name or ticket.guest_email or '买家', 'email': ticket.guest_email, 'id': ticket.user_id},
                  assignee_name='', shop_name='', order=None, context_errors=[])
    if ticket.seller_tenant_id:
        try:
            shop = await platform_client.seller_shop_by_tenant(ticket.seller_tenant_id, db=db)
            result['shop_name'] = shop.get('store_name') or ''
        except HTTPException:
            result['context_errors'].append('shop')
    # Context outages do not hide messages or silently fabricate customer/order data.
    if ticket.user_id:
        try:
            person = await platform_client.user_brief(ticket.user_id, db=db)
            result['customer'] = {'id': ticket.user_id, 'name': person.get('display_name') or person.get('email') or '买家', 'email': person.get('email', '')}
        except HTTPException:
            result['context_errors'].append('customer')
    if ticket.assignee_id:
        try:
            person = await platform_client.user_brief(ticket.assignee_id, db=db)
            result['assignee_name'] = person.get('display_name') or person.get('email') or ticket.assignee_id[:8]
        except HTTPException:
            result['context_errors'].append('assignee')
    if ticket.order_id:
        try:
            order = await order_client.order_brief(ticket.order_id, db=db)
            if order and (order.get('seller_tenant_id') or order['tenant_id']) == (ticket.seller_tenant_id or ticket.tenant_id):
                result['order'] = {key: order.get(key) for key in ('id', 'order_no', 'status', 'currency', 'total_cents')}
                result['order_no'] = order['order_no']
            else:
                result['context_errors'].append('order')
        except HTTPException:
            result['context_errors'].append('order')
    return result


@router.get("/tickets/{ticket_id}/messages")
async def messages(ticket_id: str, scope: str = Query("store"), before: str = Query("", max_length=36), after: str = Query("", max_length=36),
                   limit: int = Query(50, ge=1, le=100), auth: AuthContext = Depends(operator), db=Depends(legacy.get_db)):
    await _ticket(db, auth, scope, ticket_id)
    q = select(SupportMessage).where(SupportMessage.ticket_id == ticket_id)
    if before and after:
        raise HTTPException(400, "use only one message cursor")
    if before or after:
        cursor = await db.scalar(select(SupportMessage).where(SupportMessage.id == (before or after), SupportMessage.ticket_id == ticket_id))
        if not cursor:
            raise HTTPException(400, 'invalid message cursor')
        if after:
            q = q.where(or_(SupportMessage.created_at > cursor.created_at, and_(SupportMessage.created_at == cursor.created_at, SupportMessage.id > cursor.id)))
        else:
            q = q.where(or_(SupportMessage.created_at < cursor.created_at, and_(SupportMessage.created_at == cursor.created_at, SupportMessage.id < cursor.id)))
    ordering = (SupportMessage.created_at.asc(), SupportMessage.id.asc()) if after else (SupportMessage.created_at.desc(), SupportMessage.id.desc())
    rows = (await db.scalars(q.order_by(*ordering).limit(limit + 1))).all()
    has_more = len(rows) > limit
    page = rows[:limit]
    return {'messages': [legacy._message_json(row) for row in (page if after else reversed(page))], 'has_more': has_more,
            'next_cursor': page[-1].id if has_more else None}


@router.post("/tickets/{ticket_id}/messages")
async def send(ticket_id: str, req: SendIn, scope: str = Query("store"),
               auth: AuthContext = Depends(operator), db=Depends(legacy.get_db)):
    ticket = await _ticket(db, auth, scope, ticket_id, lock=True)
    kind = 'note' if req.kind == 'note' else 'agent'
    existing = await db.scalar(select(SupportMessage).where(SupportMessage.ticket_id == ticket_id, SupportMessage.client_message_id == req.client_message_id))
    if existing:
        if existing.user_id != auth.user_id or existing.body != req.body or existing.author_kind != kind:
            raise HTTPException(409, 'message key already used for different content')
        return {'message': legacy._message_json(existing), 'status': ticket.status, 'replayed': True}
    if ticket.status == flow.CLOSED:
        raise HTTPException(409, 'conversation is closed; reopen it first')
    if ticket.assignee_id and ticket.assignee_id != auth.user_id:
        raise HTTPException(409, 'conversation is being handled by another operator')
    person = await platform_client.user_brief(auth.user_id, db=db)
    if not ticket.assignee_id:
        ticket.assignee_id = auth.user_id
    now = legacy._now()
    row = SupportMessage(tenant_id=ticket.tenant_id, ticket_id=ticket.id, author_kind=kind,
                         user_id=auth.user_id, author_name=person.get('display_name') or '客服',
                         body=req.body, client_message_id=req.client_message_id, created_at=now)
    db.add(row)
    ticket.updated_at = now
    if req.kind == 'reply':
        ticket.message_count = (ticket.message_count or 0) + 1
        ticket.last_reply_at = now
        ticket.status = flow.PENDING_CUSTOMER
        if not ticket.first_reply_at:
            ticket.first_reply_at = now
            ticket.sla_breached = bool(ticket.sla_due_at and now > ticket.sla_due_at)
    await db.commit()
    if req.kind == 'reply':
        await legacy._notify_reply(db, ticket, True, req.body)
    return {'message': legacy._message_json(row), 'status': ticket.status, 'replayed': False}


@router.post("/tickets/{ticket_id}/read")
async def mark_read(ticket_id: str, req: ReadIn, scope: str = Query("store"),
                    auth: AuthContext = Depends(operator), db=Depends(legacy.get_db)):
    await _ticket(db, auth, scope, ticket_id, lock=True)
    row = await db.scalar(select(SupportMessage).where(SupportMessage.id == req.message_id, SupportMessage.ticket_id == ticket_id))
    if not row:
        raise HTTPException(404, 'message not found')
    state = await db.get(SupportReadState, {"tenant_id": auth.tenant_id, "ticket_id": ticket_id, "user_id": auth.user_id})
    if not state:
        db.add(SupportReadState(tenant_id=auth.tenant_id, ticket_id=ticket_id, user_id=auth.user_id, read_at=row.created_at, message_id=row.id))
    elif (state.read_at, state.message_id) < (row.created_at, row.id):
        state.read_at, state.message_id = row.created_at, row.id
    await db.commit()
    return {'ok': True}


async def _activity(db, ticket, auth, body):
    db.add(SupportMessage(tenant_id=ticket.tenant_id, ticket_id=ticket.id,
                         author_kind='event', user_id=auth.user_id,
                         author_name='处理记录', body=body + ' · 操作人 ' + auth.user_id[:8],
                         created_at=legacy._now()))


@router.post("/tickets/{ticket_id}/claim")
async def claim(ticket_id: str, scope: str = Query("store"),
                auth: AuthContext = Depends(operator), db=Depends(legacy.get_db)):
    ticket = await _ticket(db, auth, scope, ticket_id, lock=True)
    if ticket.assignee_id and ticket.assignee_id != auth.user_id:
        raise HTTPException(409, 'conversation is already assigned')
    if ticket.assignee_id != auth.user_id:
        await _activity(db, ticket, auth, "认领会话，开始接待")
    ticket.assignee_id = auth.user_id
    ticket.updated_at = legacy._now()
    await db.commit()
    return {'ok': True}


@router.post("/tickets/{ticket_id}/release")
async def release(ticket_id: str, scope: str = Query("store"),
                  auth: AuthContext = Depends(operator), db=Depends(legacy.get_db)):
    ticket = await _ticket(db, auth, scope, ticket_id, lock=True)
    if ticket.assignee_id not in (None, auth.user_id) and not auth.is_platform_admin:
        raise HTTPException(403, 'only assignee or platform operator can release')
    if ticket.assignee_id:
        await _activity(db, ticket, auth, "释放会话，交回待认领队列")
    ticket.assignee_id = None
    ticket.updated_at = legacy._now()
    await db.commit()
    return {'ok': True}


@router.post("/tickets/{ticket_id}/priority")
async def priority(ticket_id: str, req: PriorityIn, scope: str = Query("store"),
                   auth: AuthContext = Depends(operator), db=Depends(legacy.get_db)):
    ticket = await _ticket(db, auth, scope, ticket_id, lock=True)
    if ticket.assignee_id not in (None, auth.user_id) and not auth.is_platform_admin:
        raise HTTPException(403, 'conversation belongs to another operator')
    if ticket.priority != req.priority:
        labels = {"low": "低", "normal": "普通", "high": "优先", "urgent": "紧急"}
        await _activity(db, ticket, auth, "优先级调整为" + labels[req.priority])
    ticket.priority = req.priority
    if not ticket.first_reply_at:
        ticket.sla_due_at = flow.sla_due_at(ticket.created_at, req.priority)
        ticket.sla_breached = legacy._now() > ticket.sla_due_at
    ticket.updated_at = legacy._now()
    await db.commit()
    return {'ok': True}


@router.post("/tickets/{ticket_id}/status")
async def status(ticket_id: str, req: legacy.StatusIn, scope: str = Query("store"),
                 auth: AuthContext = Depends(operator), db=Depends(legacy.get_db)):
    ticket = await _ticket(db, auth, scope, ticket_id, lock=True)
    if ticket.assignee_id not in (None, auth.user_id) and not auth.is_platform_admin:
        raise HTTPException(403, 'conversation belongs to another operator')
    if req.status != ticket.status and not flow.can_transition(ticket.status, req.status):
        raise HTTPException(409, 'invalid status transition')
    if ticket.status != req.status:
        labels = {"open": "待回复", "pending_customer": "等待买家", "resolved": "已解决", "closed": "已关闭"}
        await _activity(db, ticket, auth, "会话状态调整为" + labels[req.status])
    ticket.status = req.status
    ticket.closed_at = legacy._now() if req.status == flow.CLOSED else None
    ticket.updated_at = legacy._now()
    await db.commit()
    return {'ok': True}
