"""Internal tenant-scoped RPC for ERP notification enqueueing."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field

from MAPstore.core.config import settings
from MAPstore.core.database import get_db_for
from MAPstore.core.db_bindings import ERP
from MAPstore.services.shop_erp.apac_market import enqueue_notification


router = APIRouter(
    prefix="/internal/erp/notifications", tags=["internal-erp-notifications"])
get_db_erp = get_db_for(ERP)


def verify_internal(request: Request,
                    x_internal_token: str = Header(default="")) -> None:
    from MAPstore.core.service_credentials import require_commerce_service_request
    require_commerce_service_request(request, x_internal_token)


class NotificationEnqueueIn(BaseModel):
    tenant_id: str = Field(min_length=1, max_length=36)
    user_id: str = Field(default="", max_length=36)
    contact_id: str = Field(default="", max_length=36)
    recipient: str = Field(default="", max_length=255)
    subject: str = Field(default="", max_length=255)
    body: str = ""
    idempotency_key: str = Field(min_length=1, max_length=128)
    payload: dict = Field(default_factory=dict)
    channel: str = Field(default="", max_length=24)


@router.post("/enqueue", dependencies=[Depends(verify_internal)])
async def enqueue(req: NotificationEnqueueIn, db=Depends(get_db_erp)):
    try:
        rows = await enqueue_notification(
            db, tenant_id=req.tenant_id, user_id=req.user_id,
            contact_id=req.contact_id, recipient=req.recipient,
            subject=req.subject, body=req.body,
            idempotency_key=req.idempotency_key, payload=req.payload,
            channel=req.channel)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    await db.commit()
    return {"messages": [
        {"id": row.id, "tenant_id": row.tenant_id,
         "channel": row.channel, "status": row.status}
        for row in rows]}
