"""Narrow internal API for ERP-owned customer membership facts."""
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from sqlalchemy import select

from MAPstore.core.config import settings
from MAPstore.core.database import get_db_for
from MAPstore.core.db_bindings import ERP
from MAPstore.backend.domain.e2_customers import CUSTOMER_TIERS, CustomerProfile


router = APIRouter(prefix="/internal/erp/customers", tags=["internal-erp-customers"])
get_db = get_db_for(ERP)


def verify_internal(request: Request,
                    x_internal_token: str = Header(default="")) -> None:
    from MAPstore.core.service_credentials import require_commerce_service_request
    require_commerce_service_request(request, x_internal_token)


@router.get("/member-tier", dependencies=[Depends(verify_internal)])
async def member_tier(
        tenant_id: str = Query(..., min_length=1, max_length=36),
        user_id: str = Query(..., min_length=1, max_length=36),
        db=Depends(get_db)):
    row = await db.scalar(select(CustomerProfile).where(
        CustomerProfile.tenant_id == tenant_id,
        CustomerProfile.user_id == user_id))
    tier = (row.tier or "").strip().lower() if row else ""
    # Never pass arbitrary database text into pricing policy evaluation.
    return {"tier": tier if tier in CUSTOMER_TIERS else ""}
