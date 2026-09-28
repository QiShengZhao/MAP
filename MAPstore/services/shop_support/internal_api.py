"""Support service internal RPCs.  Never expose this router through ingress."""
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field

from MAPstore.core.config import settings
from MAPstore.core.database import get_db_for
from MAPstore.core.db_bindings import SUPPORT

router = APIRouter(prefix="/internal/support", tags=["internal-support"])
get_db = get_db_for(SUPPORT)


def verify_internal(request: Request,
                    x_internal_token: str = Header(default="")) -> None:
    from MAPstore.core.service_credentials import require_commerce_service_request
    require_commerce_service_request(request, x_internal_token)


class SlaBreachIn(BaseModel):
    now: str = Field(min_length=1, max_length=64)
    tenant_id: str = Field(default="", max_length=36)


@router.post("/maintenance/sla-breaches",
             dependencies=[Depends(verify_internal)])
async def sla_breaches(req: SlaBreachIn, db=Depends(get_db)):
    from MAPstore.services.shop_support.maintenance import scan_sla_breaches
    return {"marked": await scan_sla_breaches(
        db, now=req.now, tenant_id=req.tenant_id)}
