"""order 域内部端点：供 catalog（评价资格）与 support（工单挂单/访客验证）
经 service_client 跨库取数。

仅服务间可调（X-Internal-Token）；/internal/* 不进 Ingress。
"""
import logging

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field

from app.config import settings
from app.infra.db import get_db_for
from app.infra.db_bindings import ORDER
from app.infra.service_client import OrderClient

log = logging.getLogger("api.shop.order.internal")
router = APIRouter(prefix="/internal/orders", tags=["internal"])
get_db = get_db_for(ORDER)


def verify_internal(x_internal_token: str = Header(...)):
    if x_internal_token != settings.INTERNAL_TOKEN:
        raise HTTPException(403, "forbidden")


class GuestVerifyIn(BaseModel):
    order_no: str = Field(min_length=1, max_length=64)
    token: str = Field(min_length=1, max_length=128)


class OrderIdsIn(BaseModel):
    order_ids: list[str] = Field(min_length=1, max_length=500)


@router.post("/order-nos", dependencies=[Depends(verify_internal)])
async def order_nos(req: OrderIdsIn, db=Depends(get_db)):
    client = OrderClient(force_local=True)
    return {"order_nos": await client.order_nos(req.order_ids, db)}


@router.get("/delivered-items/{user_id}",
            dependencies=[Depends(verify_internal)])
async def delivered_items(user_id: str, db=Depends(get_db)):
    client = OrderClient(force_local=True)
    return {"items": await client.delivered_items(user_id, db)}


@router.get("/review-item/{order_item_id}",
            dependencies=[Depends(verify_internal)])
async def review_item(order_item_id: str, user_id: str = Query(...),
                      db=Depends(get_db)):
    client = OrderClient(force_local=True)
    info = await client.review_item(order_item_id, user_id, db)
    if not info:
        raise HTTPException(404, "order item not found")
    return info


@router.get("/{order_id}/brief", dependencies=[Depends(verify_internal)])
async def order_brief(order_id: str,
                      tenant_id: str = Query(""),
                      user_id: str = Query(""),
                      db=Depends(get_db)):
    """订单概要；带 tenant_id+user_id 时附加归属校验（挂单场景）。"""
    client = OrderClient(force_local=True)
    if tenant_id or user_id:
        brief = await client.order_brief_for_user(
            order_id, tenant_id, user_id, db)
    else:
        brief = await client.order_brief(order_id, db)
    if not brief:
        raise HTTPException(404, "order not found")
    return brief


@router.post("/verify-guest", dependencies=[Depends(verify_internal)])
async def verify_guest(req: GuestVerifyIn, db=Depends(get_db)):
    client = OrderClient(force_local=True)
    brief = await client.verify_guest_order(req.order_no, req.token, db)
    if not brief:
        raise HTTPException(404, "order not found")
    return brief
