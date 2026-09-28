import hashlib
import secrets
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import case, func, select, or_, and_

from MAPstore.runtime.auth import AuthContext, get_auth
from MAPstore.backend.domain.support_models import SupportMessage, SupportReplyTemplate, SupportTicket
from MAPstore.core.database import (
    get_db_for, set_service_context, set_tenant_context)
from MAPstore.runtime.commerce_authority_client import commerce_authority_client as platform_client
from MAPstore.runtime.order_client import order_client
from MAPstore.core.db_bindings import SUPPORT
from MAPstore.services.shop_support import support_flow as flow

# 本服务只连自己的逻辑库；跨库数据一律走 RPC，不再直接 select 别人的表
get_db = get_db_for(SUPPORT)

router = APIRouter(prefix="/v1/support", tags=["support"])

MAX_PAGE = 100
MAX_OPEN_PER_USER = 20          # 防止单个账号刷爆工单台
_TEMPLATE_LOCALES = frozenset({"en", "ja", "de", "fr", "es"})
_TEMPLATE_CATEGORIES = frozenset({
    "shipping", "returns", "invoice", "compliance"})


class TicketIn(BaseModel):
    subject: str = Field(min_length=1, max_length=255)
    body: str = Field(min_length=1, max_length=10_000)
    priority: str = Field("normal", pattern="^(low|normal|high|urgent)$")
    order_id: str | None = Field(None, max_length=36)
    # IANA 时区；非法值回落 UTC，不挡建单
    timezone: str = Field("UTC", max_length=64)


class GuestTicketIn(BaseModel):
    """访客凭订单号 + 下单时拿到的令牌开工单，不另发一套凭据。"""
    order_no: str = Field(min_length=1, max_length=64)
    token: str = Field(min_length=1, max_length=128)
    subject: str = Field(min_length=1, max_length=255)
    body: str = Field(min_length=1, max_length=10_000)
    timezone: str = Field("UTC", max_length=64)


class GuestLookupIn(BaseModel):
    order_no: str = Field(min_length=1, max_length=64)
    token: str = Field(min_length=1, max_length=128)


class GuestReplyIn(GuestLookupIn):
    body: str = Field(min_length=1, max_length=10_000)


class MessageIn(BaseModel):
    body: str = Field(min_length=1, max_length=10_000)


class StatusIn(BaseModel):
    status: str = Field(pattern="^(open|pending_customer|resolved|closed)$")


class AssignIn(BaseModel):
    # 省略或空串 = 认领给当前客服自己
    assignee_id: str | None = Field(None, max_length=36)


def _now() -> datetime:
    return datetime.utcnow()


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest() if token else ""


def _norm_timezone(raw: str) -> str:
    tz = (raw or "UTC").strip() or "UTC"
    if tz.upper() == "UTC":
        return "UTC"
    # 宽松校验 Area/City，避免依赖 zoneinfo 全量数据挡建单
    if len(tz) > 64 or "/" not in tz:
        return "UTC"
    return tz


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
        "timezone": getattr(ticket, "timezone", None) or "UTC",
        "sla_due_at": (ticket.sla_due_at.isoformat()
                       if getattr(ticket, "sla_due_at", None) else None),
        "first_reply_at": (ticket.first_reply_at.isoformat()
                           if getattr(ticket, "first_reply_at", None) else None),
        "sla_breached": bool(getattr(ticket, "sla_breached", False)),
        "assignee_id": getattr(ticket, "assignee_id", None) or None,
        "order_id": ticket.order_id,
        "order_no": order_no or ticket.order_no,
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
        .where(SupportMessage.ticket_id == ticket_id, SupportMessage.author_kind.notin_(("note", "event")))
        .order_by(SupportMessage.created_at.desc(), SupportMessage.id.desc())
        .limit(limit))).all()
    return [_message_json(m) for m in reversed(rows)]


async def _ticket_detail(db, ticket: SupportTicket) -> dict:
    order_no = ""
    if ticket.order_id:
        brief = await order_client.order_brief(ticket.order_id, db=db)
        order_no = brief["order_no"] if brief else ""
    data = _ticket_row(ticket, order_no)
    data["messages"] = await _load_messages(db, ticket.id)
    return data


async def _append(db, ticket: SupportTicket, body: str, *, by_agent: bool,
                  user_id: str | None, author_name: str = "") -> SupportMessage:
    """追加一条消息：只 INSERT，不碰已有行，天然没有并发覆盖问题。"""
    message = SupportMessage(
        tenant_id=ticket.tenant_id,
        ticket_id=ticket.id,
        author_kind="agent" if by_agent else "customer",
        user_id=user_id,
        author_name=author_name or "",
        body=body,
    )
    db.add(message)
    ticket.message_count = (ticket.message_count or 0) + 1
    ticket.last_reply_at = _now()
    ticket.updated_at = _now()
    ticket.status = flow.next_status_after_reply(ticket.status, by_agent)
    if ticket.status != flow.CLOSED:
        ticket.closed_at = None
    # 客服首次回复记首响；之后客户再催也不清零
    if by_agent and not getattr(ticket, "first_reply_at", None):
        ticket.first_reply_at = _now()
        if ticket.sla_due_at and ticket.first_reply_at <= ticket.sla_due_at:
            ticket.sla_breached = False

    return message


async def _notify_reply(db, ticket: SupportTicket, by_agent: bool,
                        body: str) -> None:
    """客服回复要通知到人，否则客户只能靠自己回来刷页面。"""
    from MAPstore.backend.platform_services import shop_mail
    try:
        if by_agent:
            to = ticket.guest_email
            if not to and ticket.user_id:
                to = (await platform_client.user_brief(
                    ticket.user_id, db=db))["email"]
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
    平台运营者可以跨租户处理；租户 owner/admin 只在处理本租户**别人**的
    工单时才算客服，处理自己的工单时仍然是客户。
    """
    if auth.is_platform_admin:
        return True
    if (ticket is not None and auth.tenant_id == (ticket.seller_tenant_id or ticket.tenant_id)
            and auth.is_admin):
        return ticket.user_id != auth.user_id
    return False


def _visible(q, auth: AuthContext):
    """可见范围。

    平台客服必须跨租户可见：买家各自在自己的租户里，按 auth.tenant_id 过滤
    的话运营者永远看不到买家工单，这套系统对它声称的用途根本不通。
    """
    if auth.is_platform_admin:
        return q
    own = and_(SupportTicket.tenant_id == auth.tenant_id, SupportTicket.user_id == auth.user_id)
    if auth.is_admin:
        return q.where(or_(own, SupportTicket.seller_tenant_id == auth.tenant_id,
                           and_(SupportTicket.seller_tenant_id == "", SupportTicket.tenant_id == auth.tenant_id)))
    return q.where(own)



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


async def _get_owned(db, ticket_id: str, auth: AuthContext, *, lock: bool = False) -> SupportTicket:
    if auth.is_platform_admin:
        await set_service_context(db)
    statement = _visible(select(SupportTicket).where(SupportTicket.id == ticket_id), auth)
    ticket = await db.scalar(statement.with_for_update() if lock else statement)
    # 无权访问一律 404，不用 403——403 会确认工单号确实存在
    if not ticket:
        raise HTTPException(404, "ticket not found")
    return ticket


async def _guest_ticket(db, order_no: str, token: str,
                        ticket_id: str = "") -> tuple[SupportTicket, dict]:
    """访客凭订单号 + 令牌换工单；两者都对才放行。

    令牌哈希比对在 order 域内完成（support 库没有订单表，也拿不到
    guest_token_hash），这里只消费验证结果。
    """
    order = await order_client.verify_guest_order(order_no, token, db=db)
    if not order:
        raise HTTPException(404, "order not found")
    await set_service_context(db)  # order token was verified by its owner above
    q = select(SupportTicket).where(SupportTicket.order_id == order["id"],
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
    order = None
    if req.order_id:
        # 只能挂自己的订单，否则工单会泄露他人订单号（归属校验在 order 域）
        order = await order_client.order_brief_for_user(
            req.order_id, auth.tenant_id, auth.user_id, db=db)
        if not order:
            raise HTTPException(404, "order not found")
        order_id = order["id"]

    live = await db.scalar(select(func.count(SupportTicket.id)).where(
        SupportTicket.tenant_id == auth.tenant_id,
        SupportTicket.user_id == auth.user_id,
        SupportTicket.status.in_(flow.ACTIVE_STATUSES)))
    if (live or 0) >= MAX_OPEN_PER_USER:
        raise HTTPException(429, "too many open tickets")

    person = await platform_client.user_brief(auth.user_id, db=db)
    created = _now()
    ticket = SupportTicket(
        tenant_id=auth.tenant_id,
        customer_name=(person.get("display_name") or "")[:128],
        guest_email=person.get("email") or "",
        user_id=auth.user_id,
        order_id=order_id,
        seller_tenant_id=(order or {}).get("seller_tenant_id", ""),
        order_no=(order or {}).get("order_no", ""),
        subject=req.subject.strip(),
        priority=req.priority,
        timezone=_norm_timezone(req.timezone),
        status=flow.OPEN,
        messages=[],
        last_reply_at=created,
        created_at=created,
        sla_due_at=flow.sla_due_at(created, req.priority),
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
    if auth.is_platform_admin:
        await set_service_context(db)
    q = _visible(select(SupportTicket), auth)
    if status:
        if status not in flow.ALL_STATUSES:
            raise HTTPException(400, "unknown status")
        q = q.where(SupportTicket.status == status)

    total = await db.scalar(
        select(func.count()).select_from(q.subquery())) or 0
    rows = (await db.scalars(
        q.order_by(*_order_by(sort)).limit(limit).offset(offset))).all()

    # 订单号批量取（order 域数据，一次客户端调用，避免每张工单一次查询）
    order_nos = await order_client.order_nos(
        [t.order_id for t in rows if t.order_id], db=db)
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
    ticket = await _get_owned(db, ticket_id, auth, lock=True)
    if ticket.status == flow.CLOSED:
        # 关单后要续聊得先显式重开，避免客户以为发出去了其实没人看
        raise HTTPException(409, "ticket is closed; reopen it first")
    by_agent = _is_agent(auth, ticket)
    if by_agent and ticket.assignee_id not in (None, auth.user_id):
        raise HTTPException(409, "ticket is being handled by another operator")
    name = ""
    if by_agent:
        name = (await platform_client.user_brief(
            auth.user_id, db=db))["display_name"]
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
    ticket = await _get_owned(db, ticket_id, auth, lock=True)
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


@router.post("/tickets/{ticket_id}/assign")
async def assign_ticket(ticket_id: str, req: AssignIn,
                        auth: AuthContext = Depends(get_auth),
                        db=Depends(get_db)):
    """分派给具体客服，避免多客服撞单；租户管理员可认领本店工单。"""
    if not auth.is_platform_admin and not auth.is_admin:
        raise HTTPException(403, "support agent role required")
    ticket = await _get_owned(db, ticket_id, auth, lock=True)
    target_id = (req.assignee_id or "").strip() or auth.user_id
    if not auth.is_platform_admin and target_id != auth.user_id:
        raise HTTPException(403, "tenant admins can only assign themselves")
    assignee = await platform_client.user_brief(target_id, db=db)
    if not assignee["exists"]:
        raise HTTPException(400, "assignee not found")
    if auth.is_platform_admin:
        if not assignee["is_platform_admin"]:
            raise HTTPException(400, "assignee must be a platform support agent")
    elif target_id != auth.user_id or not auth.is_admin:
        raise HTTPException(400, "assignee must be a tenant admin")
    if ticket.assignee_id not in (None, target_id) and not auth.is_platform_admin:
        raise HTTPException(409, "ticket is already assigned")
    ticket.assignee_id = assignee["id"]
    ticket.updated_at = _now()
    await db.commit()
    await db.refresh(ticket)
    return await _ticket_detail(db, ticket)


_SEED_TEMPLATES = [
    ("en", "shipping", "Tracking update",
     "Hi, thanks for reaching out. Your shipment is in transit. "
     "You can follow live tracking on the order page. "
     "Reply here if the status stalls for more than 48 hours."),
    ("en", "returns", "Return window",
     "Hi, you can open a return from the order page within the eligible window. "
     "Once approved we will email the return label. Please keep the original packaging."),
    ("en", "invoice", "VAT / invoice",
     "Hi, we can issue a commercial invoice / VAT receipt for this order. "
     "Please reply with your company legal name, VAT ID (if any), and billing address."),
    ("en", "compliance", "Compliance documents",
     "Hi, for regulated items we can share the available certificates "
     "(e.g. CE / FCC / UN38.3) on request. Tell us which market you need them for."),
    ("ja", "shipping", "配送状況",
     "お問い合わせありがとうございます。ご注文の荷物は輸送中です。"
     "注文ページで追跡できます。48時間以上更新がない場合はご連絡ください。"),
    ("ja", "invoice", "請求書 / VAT",
     "請求書（インボイス）を発行できます。会社の正式名称・VAT番号（あれば）・"
     "請求先住所を返信ください。"),
    ("de", "shipping", "Sendungsstatus",
     "Danke für Ihre Nachricht. Ihre Sendung ist unterwegs. "
     "Den Live-Status finden Sie auf der Bestellseite."),
    ("de", "invoice", "Rechnung / USt",
     "Wir können eine Handelsrechnung ausstellen. Bitte senden Sie Firmenname, "
     "USt-IdNr. (falls vorhanden) und Rechnungsadresse."),
    ("fr", "shipping", "Suivi livraison",
     "Merci pour votre message. Votre colis est en transit. "
     "Le suivi est disponible sur la page de commande."),
    ("fr", "invoice", "Facture / TVA",
     "Nous pouvons émettre une facture. Merci d'indiquer la raison sociale, "
     "le n° de TVA (le cas échéant) et l'adresse de facturation."),
    ("es", "shipping", "Seguimiento",
     "Gracias por contactarnos. Su envío está en tránsito. "
     "Puede ver el seguimiento en la página del pedido."),
    ("es", "invoice", "Factura / IVA",
     "Podemos emitir factura. Indique el nombre legal, NIF/IVA (si aplica) "
     "y dirección de facturación."),
]


async def _ensure_templates(db) -> None:
    """迁移种子或全新库：表空时补默认话术。"""
    n = await db.scalar(select(func.count()).select_from(SupportReplyTemplate))
    if n:
        return
    for locale, category, title, body in _SEED_TEMPLATES:
        db.add(SupportReplyTemplate(
            locale=locale, category=category, title=title, body=body))
    await db.commit()


@router.get("/templates")
async def list_templates(
        locale: str | None = Query(None),
        category: str | None = Query(None),
        auth: AuthContext = Depends(get_auth),
        db=Depends(get_db)):
    """客服话术模板库；买家不可见。"""
    if not auth.is_platform_admin and not auth.is_admin:
        raise HTTPException(403, "support agent role required")
    await _ensure_templates(db)
    q = select(SupportReplyTemplate).where(SupportReplyTemplate.active.is_(True))
    if locale:
        loc = locale.strip().lower()
        if loc not in _TEMPLATE_LOCALES:
            raise HTTPException(400, "unsupported locale")
        q = q.where(SupportReplyTemplate.locale == loc)
    if category:
        if category not in _TEMPLATE_CATEGORIES:
            raise HTTPException(400, "unknown category")
        q = q.where(SupportReplyTemplate.category == category)
    rows = (await db.scalars(
        q.order_by(SupportReplyTemplate.locale, SupportReplyTemplate.category,
                   SupportReplyTemplate.title))).all()
    return {"templates": [
        {"id": t.id, "locale": t.locale, "category": t.category,
         "title": t.title, "body": t.body}
        for t in rows
    ]}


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
    order = await order_client.verify_guest_order(
        req.order_no, req.token, db=db)
    if not order:
        raise HTTPException(404, "order not found")

    await set_service_context(db)  # authenticated guest order proof
    live = await db.scalar(select(func.count(SupportTicket.id)).where(
        SupportTicket.order_id == order["id"],
        SupportTicket.status.in_(flow.ACTIVE_STATUSES)))
    if (live or 0) >= 5:
        raise HTTPException(429, "too many open tickets for this order")

    created = _now()
    ticket = SupportTicket(
        tenant_id=order["tenant_id"],
        user_id=None,
        order_id=order["id"],
        guest_email=order["guest_email"],
        seller_tenant_id=order.get("seller_tenant_id", ""),
        order_no=order.get("order_no", ""),
        subject=req.subject.strip(),
        priority="normal",
        timezone=_norm_timezone(req.timezone),
        status=flow.OPEN,
        messages=[],
        last_reply_at=created,
        created_at=created,
        sla_due_at=flow.sla_due_at(created, "normal"),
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


# --------------------------------------------------------------------------
# 买家前台联系表单（/v1/shop/contact）
# --------------------------------------------------------------------------
# 前台的「联系我们」不挂在订单上，但落到同一个工单台——客服不需要再多开
# 一个收件箱，售前咨询与售后报修在一个队列里排 SLA。
shop_router = APIRouter(prefix="/v1/shop", tags=["shop-support"])

MAX_OPEN_PER_CONTACT_EMAIL = 5   # 同一邮箱未关闭的咨询上限，挡表单刷单


class ContactIn(BaseModel):
    name: str = Field("", max_length=64)
    email: EmailStr
    subject: str = Field("", max_length=255)
    message: str = Field(min_length=1, max_length=10_000)
    timezone: str = Field("UTC", max_length=64)


@shop_router.post("/contact")
async def create_contact_message(req: ContactIn, db=Depends(get_db)):
    """联系表单（免登录，不需要订单号）。

    与 /guest/tickets 的区别是这里没有订单可验证，因此访问控制只能靠
    「同一邮箱未关闭咨询数」上限；正文里带上留言人姓名，客服回信时能称呼。
    """
    tenant_id = await platform_client.platform_tenant_id(db)
    await set_tenant_context(db, tenant_id)
    email = req.email.strip().lower()

    live = await db.scalar(select(func.count(SupportTicket.id)).where(
        SupportTicket.guest_email == email,
        SupportTicket.order_id.is_(None),
        SupportTicket.status.in_(flow.ACTIVE_STATUSES)))
    if (live or 0) >= MAX_OPEN_PER_CONTACT_EMAIL:
        raise HTTPException(429, "too many open enquiries for this email")

    created = _now()
    subject = req.subject.strip() or f"Contact form — {email}"
    ticket = SupportTicket(
        tenant_id=tenant_id,
        user_id=None,
        order_id=None,
        guest_email=email,
        customer_name=req.name.strip(),
        seller_tenant_id=tenant_id,
        subject=subject,
        priority="normal",
        timezone=_norm_timezone(req.timezone),
        status=flow.OPEN,
        messages=[],
        last_reply_at=created,
        created_at=created,
        sla_due_at=flow.sla_due_at(created, "normal"),
    )
    db.add(ticket)
    await db.flush()
    name = req.name.strip()
    body = f"[{name}] {req.message.strip()}" if name else req.message.strip()
    await _append(db, ticket, body, by_agent=False, user_id=None)
    ticket.status = flow.OPEN
    await db.commit()
    await db.refresh(ticket)
    return {"ok": True, "ticket_id": ticket.id}
