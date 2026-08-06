from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import AuthContext, get_auth
from app.domain.models import SupportTicket, uid
from app.infra.db import get_db

router = APIRouter(prefix="/v1/support", tags=["support"])


class TicketIn(BaseModel):
    subject: str = Field(min_length=1, max_length=255)
    body: str = Field(min_length=1, max_length=10_000)
    priority: str = Field("normal", pattern="^(low|normal|high|urgent)$")


class MessageIn(BaseModel):
    body: str = Field(min_length=1, max_length=10_000)


def _ticket_json(ticket: SupportTicket) -> dict:
    return {
        "id": ticket.id,
        "subject": ticket.subject,
        "status": ticket.status,
        "priority": ticket.priority,
        "messages": ticket.messages or [],
        "created_at": ticket.created_at.isoformat(),
        "updated_at": ticket.updated_at.isoformat(),
    }


def _append_message(ticket: SupportTicket, auth: AuthContext, body: str) -> None:
    messages = list(ticket.messages or [])
    messages.append({
        "id": uid(),
        "user_id": auth.user_id,
        "body": body,
        "created_at": datetime.utcnow().isoformat(),
    })
    ticket.messages = messages
    ticket.updated_at = datetime.utcnow()


@router.post("/tickets")
async def create_ticket(req: TicketIn, auth: AuthContext = Depends(get_auth),
                        db=Depends(get_db)):
    ticket = SupportTicket(
        tenant_id=auth.tenant_id,
        user_id=auth.user_id,
        subject=req.subject.strip(),
        priority=req.priority,
        messages=[],
    )
    db.add(ticket)
    await db.flush()
    _append_message(ticket, auth, req.body.strip())
    await db.commit()
    await db.refresh(ticket)
    return _ticket_json(ticket)


@router.get("/tickets")
async def list_tickets(auth: AuthContext = Depends(get_auth),
                        db=Depends(get_db)):
    q = select(SupportTicket).where(
        SupportTicket.tenant_id == auth.tenant_id)
    if not auth.is_admin:
        q = q.where(SupportTicket.user_id == auth.user_id)
    rows = (await db.scalars(q.order_by(SupportTicket.updated_at.desc()))).all()
    return {"tickets": [_ticket_json(ticket) for ticket in rows]}


@router.get("/tickets/{ticket_id}")
async def get_ticket(ticket_id: str, auth: AuthContext = Depends(get_auth),
                     db=Depends(get_db)):
    ticket = await db.scalar(select(SupportTicket).where(
        SupportTicket.id == ticket_id,
        SupportTicket.tenant_id == auth.tenant_id))
    if not ticket or (not auth.is_admin and ticket.user_id != auth.user_id):
        raise HTTPException(404, "ticket not found")
    return _ticket_json(ticket)


@router.post("/tickets/{ticket_id}/messages")
async def add_message(ticket_id: str, req: MessageIn,
                      auth: AuthContext = Depends(get_auth),
                      db=Depends(get_db)):
    ticket = await db.scalar(select(SupportTicket).where(
        SupportTicket.id == ticket_id,
        SupportTicket.tenant_id == auth.tenant_id))
    if not ticket or (not auth.is_admin and ticket.user_id != auth.user_id):
        raise HTTPException(404, "ticket not found")
    if ticket.status == "closed":
        raise HTTPException(409, "ticket is closed")
    _append_message(ticket, auth, req.body.strip())
    ticket.status = "pending_customer" if auth.is_admin else "open"
    await db.commit()
    await db.refresh(ticket)
    return _ticket_json(ticket)


@router.post("/tickets/{ticket_id}/close")
async def close_ticket(ticket_id: str, auth: AuthContext = Depends(get_auth),
                       db=Depends(get_db)):
    ticket = await db.scalar(select(SupportTicket).where(
        SupportTicket.id == ticket_id,
        SupportTicket.tenant_id == auth.tenant_id))
    if not ticket or (not auth.is_admin and ticket.user_id != auth.user_id):
        raise HTTPException(404, "ticket not found")
    ticket.status = "closed"
    await db.commit()
    return _ticket_json(ticket)
