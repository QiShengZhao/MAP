"""批次 D · D1 拆单/合单/改址/改品/补发的商家后台薄封装。

真正服务层在 ``MAPstore.services.shop_order.order_operations``；这里只负责 HTTP 形状、
租户/角色守卫与异常转 HTTP 状态码。订单在 ORDER 库，故用 ``session_for(ORDER)``。
"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.api.deps import AuthContext, get_auth, require_role
from app.infra.db import session_for
from app.infra.db_bindings import ORDER
from MAPstore.services.shop_erp.stock_ops import InsufficientStockError
from MAPstore.services.shop_order.order_operations import (
    change_order_address, merge_orders, replace_order_item,
    reship_order_item, split_order_item)


router = APIRouter(prefix="/v1/erp/orders", tags=["shop-erp-order-ops"])
_erp_operator = require_role("owner", "admin", "operator", "manager")


class SplitIn(BaseModel):
    order_item_id: str
    qty: int = Field(gt=0)
    reason: str = Field(default="", max_length=2000)


class MergeIn(BaseModel):
    order_ids: list[str] = Field(min_length=2)
    reason: str = Field(default="", max_length=2000)


class AddressIn(BaseModel):
    address: dict
    reason: str = Field(default="", max_length=2000)


class ReplaceItemIn(BaseModel):
    order_item_id: str
    replacement_product_id: str
    reason: str = Field(default="", max_length=2000)


class ReshipIn(BaseModel):
    order_item_id: str
    qty: int = Field(default=1, gt=0)
    reason: str = Field(default="", max_length=2000)


def _err(exc: Exception) -> HTTPException:
    msg = str(exc)
    if "not found" in msg:
        return HTTPException(404, msg)
    if isinstance(exc, InsufficientStockError):
        return HTTPException(409, msg)
    return HTTPException(400, msg)


async def _run(fn, **kwargs):
    try:
        async with session_for(ORDER) as db:
            result = await fn(db, **kwargs)
            await db.commit()
            return result
    except (ValueError, InsufficientStockError) as exc:
        raise _err(exc) from exc


@router.post("/{order_id}/split")
async def split_order(order_id: str, req: SplitIn,
                      auth: AuthContext = Depends(_erp_operator)):
    return {"ok": True, "child_order_id": (
        await _run(split_order_item, tenant_id=auth.tenant_id,
                   order_id=order_id, order_item_id=req.order_item_id,
                   qty=req.qty, reason=req.reason, actor_id=auth.user_id,
                   actor_kind="user")).id}


@router.post("/merge")
async def merge_orders_api(req: MergeIn,
                           auth: AuthContext = Depends(_erp_operator)):
    main = await _run(merge_orders, tenant_id=auth.tenant_id,
                      order_ids=req.order_ids, reason=req.reason,
                      actor_id=auth.user_id)
    return {"ok": True, "order_id": main.id}


@router.patch("/{order_id}/address")
async def change_address(order_id: str, req: AddressIn,
                         auth: AuthContext = Depends(_erp_operator)):
    order = await _run(change_order_address, tenant_id=auth.tenant_id,
                       order_id=order_id, address=req.address,
                       reason=req.reason, actor_id=auth.user_id)
    return {"ok": True, "order_id": order.id}


@router.patch("/{order_id}/items/{order_item_id}")
async def replace_item(order_id: str, order_item_id: str,
                       req: ReplaceItemIn,
                       auth: AuthContext = Depends(_erp_operator)):
    item = await _run(replace_order_item, tenant_id=auth.tenant_id,
                      order_id=order_id, order_item_id=order_item_id,
                      replacement_product_id=req.replacement_product_id,
                      reason=req.reason, actor_id=auth.user_id)
    return {"ok": True, "order_item_id": item.id}


@router.post("/{order_id}/reship")
async def reship(order_id: str, req: ReshipIn,
                 auth: AuthContext = Depends(_erp_operator)):
    child = await _run(reship_order_item, tenant_id=auth.tenant_id,
                       order_id=order_id, order_item_id=req.order_item_id,
                       qty=req.qty, reason=req.reason,
                       actor_id=auth.user_id)
    return {"ok": True, "child_order_id": child.id}
