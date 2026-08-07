import hashlib
import secrets
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import case, func, select

from app.api.deps import AuthContext, get_auth
from app.domain.models import Order, SupportMessage, SupportTicket, User
from app.infra.db import get_db_for
from app.infra.db_bindings import SUPPORT
from services.shop_support import support_flow as flow

# 本服务只连自己的逻辑库；跨库数据一律走 RPC，不再直接 select 别人的表
get_db = get_db_for(SUPPORT)

router = APIRouter(prefix="/v1/support", tags=["support"])

MAX_PAGE = 100
MAX_OPEN_PER_USER = 20          # 防止单个账号刷爆工单台


class TicketIn(BaseModel):
    subject: str = Field(min_length=1, max_length=255)
    body: str = Field(min_length=1, max_length=10_000)
    priority: str = Field("normal", pattern="^(low|normal|high|urgent)$")
    order_id: str | None = Field(None, max_length=36)


class GuestTicketIn(BaseModel):
    """访客凭订单号 + 下单时拿到的令牌开工单，不另发一套凭据。"""
    order_no: str = Field(min_length=1, max_length=64)
    token: str = Field(min_length=1, max_length=128)
    subject: str = Field(min_length=1, max_length=255)
    body: str = Field(min_length=1, max_length=10_000)


class GuestLookupIn(BaseModel):
    order_no: str = Field(min_length=1, max_length=64)
    token: str = Field(min_length=1, max_length=128)


class GuestReplyIn(GuestLookupIn):
    body: str = Field(min_length=1, max_length=10_000)


class MessageIn(BaseModel):
    body: str = Field(min_length=1, max_length=10_000)


class StatusIn(BaseModel):
    status: str = Field(pattern="^(open|pending_customer|resolved|closed)$")


def _now() -> datetime:
    return datetime.utcnow()


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest() if token else ""


def _ticket_row(ticket: SupportTicket, order_no: str = "") -> dict:
    """列表用的精简视图——不内联消息体。

    原实现在列表里把每张工单的全部对话都序列化出去，管理员打开工单台就是
    一次把整个租户的客服记录拉下来。
    """
    return {
        "id": ticket.id,
        "subject": ticket.subject,
        "status": ticket.status,
        "priority": ticket.priority,
        "order_id": ticket.order_id,
        "order_no": order_no,
        "message_count": ticket.message_count or 0,
        "is_guest": not ticket.user_id,
        "created_at": ticket.created_at.isoformat(),
        "last_reply_at": (ticket.last_reply_at or ticket.created_at).isoformat(),
        "updated_at": ticket.updated_at.isoformat(),
    }


def _message_json(msg: SupportMessage) -> dict:
    return {
        "id": msg.id,
        "author_kind": msg.author_kind,
        "author_name": msg.author_name,
        "body": msg.body,
        "created_at": msg.created_at.isoformat(),
    }


async def _load_messages(db, ticket_id: str, limit: int = 200) -> list[dict]:
    rows = (await db.scalars(
        select(SupportMessage)
        .where(SupportMessage.ticket_id == ticket_id)
        .order_by(SupportMessage.created_at.asc(), SupportMessage.id.asc())
        .limit(limit))).all()
    return [_message_json(m) for m in rows]


async def _ticket_detail(db, ticket: SupportTicket) -> dict:
    order_no = ""
    if ticket.order_id:
        order_no = await db.scalar(
            select(Order.order_no).where(Order.id == ticket.order_id)) or ""
    data = _ticket_row(ticket, order_no)
    data["messages"] = await _load_messages(db, ticket.id)
    return data


async def _append(db, ticket: SupportTicket, body: str, *, by_agent: bool,
                  user_id: str | None, author_name: str = "") -> None:
    """追加一条消息：只 INSERT，不碰已有行，天然没有并发覆盖问题。"""
    db.add(SupportMessage(
        tenant_id=ticket.tenant_id,
        ticket_id=ticket.id,
        author_kind="agent" if by_agent else "customer",
        user_id=user_id,
        author_name=author_name or "",
        body=body,
    ))
    ticket.message_count = (ticket.message_count or 0) + 1
    ticket.last_reply_at = _now()
    ticket.updated_at = _now()
    ticket.status = flow.next_status_after_reply(ticket.status, by_agent)
    if ticket.status != flow.CLOSED:
        ticket.closed_at = None


async def _notify_reply(db, ticket: SupportTicket, by_agent: bool,
                        body: str) -> None:
    """客服回复要通知到人，否则客户只能靠自己回来刷页面。"""
    from app.platform_services import shop_mail
    try:
        if by_agent:
            to = ticket.guest_email
            if not to and ticket.user_id:
                to = await db.scalar(
                    select(User.email).where(User.id == ticket.user_id)) or ""
            if to:
                await shop_mail.send_email(
                    to, f"[MAP Shop] 工单已回复：{ticket.subject}",
                    f"{body}\n\n工单号：{ticket.id}")
        else:
            await shop_mail._send_admin(
                f"[MAP Shop] 工单有新回复：{ticket.subject}",
                f"{body}\n\n工单号：{ticket.id}")
    except Exception:                       # 通知失败不能拖垮回复本身
        pass


def _is_agent(auth: AuthContext, ticket: SupportTicket | None = None) -> bool:
    """判断这次操作的人是不是"客服"。

    不能用 auth.is_admin：它的含义是「自己租户的 owner/admin」，而自助注册的
    用户天然就是自己租户的 owner，等于对几乎所有人都为真——客户回复自己的
    工单会被记成客服回复，状态也会翻反。
    平台运营者（is_platform_admin）才是商城客服；租户 owner 只在处理**别人**
    的工单时才算客服，处理自己的工单时仍然是客户。
    """
    if auth.is_platform_admin:
        return True
    if ticket is not None and auth.is_admin:
        return ticket.user_id != auth.user_id
    return False


def _visible(q, auth: AuthContext):
    """可见范围。

    平台客服必须跨租户可见：买家各自在自己的租户里，按 auth.tenant_id 过滤
    的话运营者永远看不到买家工单，这套系统对它声称的用途根本不通。
    """
    if auth.is_platform_admin:
        return q
    q = q.where(SupportTicket.tenant_id == auth.tenant_id)
    if not auth.is_admin:
        q = q.where(SupportTicket.user_id == auth.user_id)
    return q


def _order_by(sort: str):
    """列表排序。

    `sort=priority` 是工单台的队列序，等价于 support_flow.sort_key，但必须在
    SQL 里做：客服台是分页的，只对当前这一页重排会把 urgent 留在第二页。
    """
    recent = (SupportTicket.last_reply_at.desc().nullslast(),
              SupportTicket.created_at.desc())
    if sort != "priority":
        return recent
    # 活跃单永远排在 resolved / closed 之前，避免高优先级死单压住新问题
    active_first = case(
        (SupportTicket.status.in_(flow.ACTIVE_STATUSES), 0), else_=1)
    rank = case({p: flow.priority_rank(p) for p in flow.PRIORITIES},
                value=SupportTicket.priority,
                else_=flow.priority_rank("normal"))
    return (active_first.asc(), rank.desc(), *recent)


async def _get_owned(db, ticket_id: str, auth: AuthContext) -> SupportTicket:
    ticket = await db.scalar(_visible(
        select(SupportTicket).where(SupportTicket.id == ticket_id), auth))
    # 无权访问一律 404，不用 403——403 会确认工单号确实存在
    if not ticket:
        raise HTTPException(404, "ticket not found")
    return ticket


async def _guest_ticket(db, order_no: str, token: str,
                        ticket_id: str = "") -> tuple[SupportTicket, Order]:
    """访客凭订单号 + 令牌换工单；两者都对才放行。"""
    order = await db.scalar(select(Order).where(
        Order.order_no == (order_no or "").strip()))
    digest = _hash_token((token or "").strip())
    stored = getattr(order, "guest_token_hash", "") if order else ""
    if not order or not stored or not digest:
        raise HTTPException(404, "order not found")
    if not secrets.compare_digest(stored, digest):
        raise HTTPException(404, "order not found")
    q = select(SupportTicket).where(SupportTicket.order_id == order.id,
                                    SupportTicket.user_id.is_(None))
    if ticket_id:
        q = q.where(SupportTicket.id == ticket_id)
    ticket = await db.scalar(q.order_by(SupportTicket.created_at.desc()))
    if not ticket:
        raise HTTPException(404, "ticket not found")
    return ticket, order


# --------------------------------------------------------------------------
# 登录用户
# --------------------------------------------------------------------------

@router.post("/tickets")
async def create_ticket(req: TicketIn, auth: AuthContext = Depends(get_auth),
                        db=Depends(get_db)):
    order_id = None
    if req.order_id:
        # 只能挂自己的订单，否则工单会泄露他人订单号
        order = await db.scalar(select(Order).where(
            Order.id == req.order_id, Order.tenant_id == auth.tenant_id,
            Order.user_id == auth.user_id))
        if not order:
            raise HTTPException(404, "order not found")
        order_id = order.id

    live = await db.scalar(select(func.count(SupportTicket.id)).where(
        SupportTicket.tenant_id == auth.tenant_id,
        SupportTicket.user_id == auth.user_id,
        SupportTicket.status.in_(flow.ACTIVE_STATUSES)))
    if (live or 0) >= MAX_OPEN_PER_USER:
        raise HTTPException(429, "too many open tickets")

    ticket = SupportTicket(
        tenant_id=auth.tenant_id,
        user_id=auth.user_id,
        order_id=order_id,
        subject=req.subject.strip(),
        priority=req.priority,
        status=flow.OPEN,
        messages=[],
        last_reply_at=_now(),
    )
    db.add(ticket)
    await db.flush()
    await _append(db, ticket, req.body.strip(), by_agent=False,
                  user_id=auth.user_id)
    ticket.status = flow.OPEN
    await db.commit()
    await db.refresh(ticket)
    await _notify_reply(db, ticket, False, req.body.strip())
    return await _ticket_detail(db, ticket)


@router.get("/tickets")
async def list_tickets(status: str | None = Query(None),
                       sort: str = Query("recent", pattern="^(recent|priority)$"),
                       limit: int = Query(20, ge=1, le=MAX_PAGE),
                       offset: int = Query(0, ge=0),
                       auth: AuthContext = Depends(get_auth),
                       db=Depends(get_db)):
    q = _visible(select(SupportTicket), auth)
    if status:
        if status not in flow.ALL_STATUSES:
            raise HTTPException(400, "unknown status")
        q = q.where(SupportTicket.status == status)

    total = await db.scalar(
        select(func.count()).select_from(q.subquery())) or 0
    rows = (await db.scalars(
        q.order_by(*_order_by(sort)).limit(limit).offset(offset))).all()

    # 订单号批量取，避免每张工单一次查询
    order_ids = [t.order_id for t in rows if t.order_id]
    order_nos: dict[str, str] = {}
    if order_ids:
        for oid, ono in (await db.execute(select(Order.id, Order.order_no)
                                          .where(Order.id.in_(order_ids)))).all():
            order_nos[oid] = ono
    return {
        "tickets": [_ticket_row(t, order_nos.get(t.order_id or "", ""))
                    for t in rows],
        "total": total, "limit": limit, "offset": offset, "sort": sort,
    }


@router.get("/tickets/{ticket_id}")
async def get_ticket(ticket_id: str, auth: AuthContext = Depends(get_auth),
                     db=Depends(get_db)):
    return await _ticket_detail(db, await _get_owned(db, ticket_id, auth))


@router.post("/tickets/{ticket_id}/messages")
async def add_message(ticket_id: str, req: MessageIn,
                      auth: AuthContext = Depends(get_auth),
                      db=Depends(get_db)):
    ticket = await _get_owned(db, ticket_id, auth)
    if ticket.status == flow.CLOSED:
        # 关单后要续聊得先显式重开，避免客户以为发出去了其实没人看
        raise HTTPException(409, "ticket is closed; reopen it first")
    by_agent = _is_agent(auth, ticket)
    name = ""
    if by_agent:
        name = await db.scalar(
            select(User.display_name).where(User.id == auth.user_id)) or ""
    await _append(db, ticket, req.body.strip(), by_agent=by_agent,
                  user_id=auth.user_id, author_name=name)
    await db.commit()
    await db.refresh(ticket)
    await _notify_reply(db, ticket, by_agent, req.body.strip())
    return await _ticket_detail(db, ticket)


@router.post("/tickets/{ticket_id}/status")
async def set_status(ticket_id: str, req: StatusIn,
                     auth: AuthContext = Depends(get_auth),
                     db=Depends(get_db)):
    ticket = await _get_owned(db, ticket_id, auth)
    if req.status == ticket.status:
        return await _ticket_detail(db, ticket)
    if not flow.can_transition(ticket.status, req.status):
        raise HTTPException(409,
                            f"cannot go from {ticket.status} to {req.status}")
    # resolved 是客服的判断，客户不能替客服宣布问题已解决
    if req.status == flow.RESOLVED and not _is_agent(auth, ticket):
        raise HTTPException(403, "only support agents can resolve a ticket")
    ticket.status = req.status
    ticket.closed_at = _now() if req.status == flow.CLOSED else None
    ticket.updated_at = _now()
    await db.commit()
    await db.refresh(ticket)
    return await _ticket_detail(db, ticket)


@router.post("/tickets/{ticket_id}/close")
async def close_ticket(ticket_id: str, auth: AuthContext = Depends(get_auth),
                       db=Depends(get_db)):
    """保留旧路径：0026 的客户端已经在用。"""
    return await set_status(ticket_id, StatusIn(status=flow.CLOSED), auth, db)


# --------------------------------------------------------------------------
# 访客（免登录下单的买家）
# --------------------------------------------------------------------------

@router.post("/guest/tickets")
async def create_guest_ticket(req: GuestTicketIn, db=Depends(get_db)):
    """不挂任何鉴权依赖。

    门面的 api() 未登录时仍会带上 `Authorization: Bearer null`，只要挂了
    get_auth_optional 就会被当成"带了无效凭据"直接 401，访客报修整条路不通。
    访问控制完全由订单号 + 令牌承担。
    """
    order = await db.scalar(select(Order).where(
        Order.order_no == req.order_no.strip()))
    digest = _hash_token(req.token.strip())
    stored = getattr(order, "guest_token_hash", "") if order else ""
    if not order or not stored or not digest:
        raise HTTPException(404, "order not found")
    if not secrets.compare_digest(stored, digest):
        raise HTTPException(404, "order not found")

    live = await db.scalar(select(func.count(SupportTicket.id)).where(
        SupportTicket.order_id == order.id,
        SupportTicket.status.in_(flow.ACTIVE_STATUSES)))
    if (live or 0) >= 5:
        raise HTTPException(429, "too many open tickets for this order")

    ticket = SupportTicket(
        tenant_id=order.tenant_id,
        user_id=None,
        order_id=order.id,
        guest_email=getattr(order, "guest_email", "") or "",
        subject=req.subject.strip(),
        priority="normal",
        status=flow.OPEN,
        messages=[],
        last_reply_at=_now(),
    )
    db.add(ticket)
    await db.flush()
    await _append(db, ticket, req.body.strip(), by_agent=False, user_id=None)
    ticket.status = flow.OPEN
    await db.commit()
    await db.refresh(ticket)
    await _notify_reply(db, ticket, False, req.body.strip())
    return await _ticket_detail(db, ticket)


@router.post("/guest/tickets/lookup")
async def guest_lookup(req: GuestLookupIn, db=Depends(get_db)):
    ticket, order = await _guest_ticket(db, req.order_no, req.token)
    return await _ticket_detail(db, ticket)


@router.post("/guest/tickets/reply")
async def guest_reply(req: GuestReplyIn, db=Depends(get_db)):
    ticket, order = await _guest_ticket(db, req.order_no, req.token)
    if ticket.status == flow.CLOSED:
        raise HTTPException(409, "ticket is closed; reopen it first")
    await _append(db, ticket, req.body.strip(), by_agent=False, user_id=None)
    await db.commit()
    await db.refresh(ticket)
    await _notify_reply(db, ticket, False, req.body.strip())
    return await _ticket_detail(db, ticket)


@router.post("/guest/tickets/reopen")
async def guest_reopen(req: GuestLookupIn, db=Depends(get_db)):
    ticket, order = await _guest_ticket(db, req.order_no, req.token)
    if not flow.can_transition(ticket.status, flow.OPEN):
        raise HTTPException(409, f"cannot reopen from {ticket.status}")
    ticket.status = flow.OPEN
    ticket.closed_at = None
    ticket.updated_at = _now()
    await db.commit()
    await db.refresh(ticket)
    return await _ticket_detail(db, ticket)
