"""批次 D · D1 订单操作的 ERP 门面。

订单事实和状态迁移由 shop-order 服务拥有。本模块只负责 ERP 侧的请求形状、
租户/角色守卫，并通过 :class:`ErpOrderClient` 调用订单服务内部 RPC；它不导入
订单实现，也不打开 ERP 数据库会话来执行订单写入。
"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from MAPstore.runtime.auth import AuthContext, get_auth, require_role
from MAPstore.services.shop_erp.order_client import erp_order_client


router = APIRouter(prefix="/v1/erp/orders", tags=["shop-erp-order-ops"])
_erp_operator = require_role("owner", "admin", "operator", "manager")


class SplitIn(BaseModel):
    order_item_id: str
    qty: int = Field(gt=0)
    reason: str = Field(default="", max_length=2000)
    idempotency_key: str = Field(default="", max_length=128)


class MergeIn(BaseModel):
    order_ids: list[str] = Field(min_length=2)
    reason: str = Field(default="", max_length=2000)
    idempotency_key: str = Field(default="", max_length=128)


class AddressIn(BaseModel):
    address: dict
    reason: str = Field(default="", max_length=2000)


class ReplaceItemIn(BaseModel):
    order_item_id: str
    replacement_product_id: str
    replacement_variant_id: str = ""
    reason: str = Field(default="", max_length=2000)
    idempotency_key: str = Field(default="", max_length=128)


class ReshipIn(BaseModel):
    order_item_id: str
    qty: int = Field(default=1, gt=0)
    reason: str = Field(default="", max_length=2000)
    idempotency_key: str = Field(default="", max_length=128)


def _err(exc: Exception) -> HTTPException:
    msg = str(exc)
    if "not found" in msg:
        return HTTPException(404, msg)
    return HTTPException(400, msg)


async def _run(fn, **kwargs):
    """Invoke the authoritative Order RPC; it is never executed in-process."""
    try:
        return await fn(**kwargs)
    except HTTPException:
        raise
    except ValueError as exc:
        raise _err(exc) from exc


@router.post("/{order_id}/split")
async def split_order(order_id: str, req: SplitIn,
                      auth: AuthContext = Depends(_erp_operator)):
    return {"ok": True, "child_order_id": (
        await _run(erp_order_client.split_order, tenant_id=auth.tenant_id,
                   order_id=order_id, order_item_id=req.order_item_id,
                   qty=req.qty, reason=req.reason, actor_id=auth.user_id,
                   actor_kind=auth.actor_kind,
                   idempotency_key=req.idempotency_key)).get("child_order_id", "")}


@router.post("/merge")
async def merge_orders_api(req: MergeIn,
                           auth: AuthContext = Depends(_erp_operator)):
    main = await _run(erp_order_client.merge_orders, tenant_id=auth.tenant_id,
                      order_ids=req.order_ids, reason=req.reason,
                      actor_id=auth.user_id, actor_kind=auth.actor_kind,
                      idempotency_key=req.idempotency_key)
    return {"ok": True, "order_id": main.get("order_id", "")}


@router.patch("/{order_id}/address")
async def change_address(order_id: str, req: AddressIn,
                         auth: AuthContext = Depends(_erp_operator)):
    order = await _run(erp_order_client.change_address, tenant_id=auth.tenant_id,
                       order_id=order_id, address=req.address,
                       reason=req.reason, actor_id=auth.user_id,
                       actor_kind=auth.actor_kind)
    return {"ok": True, "order_id": order.get("order_id", "")}


@router.patch("/{order_id}/items/{order_item_id}")
async def replace_item(order_id: str, order_item_id: str,
                       req: ReplaceItemIn,
                       auth: AuthContext = Depends(_erp_operator)):
    item = await _run(erp_order_client.replace_item, tenant_id=auth.tenant_id,
                      order_id=order_id, order_item_id=order_item_id,
                      replacement_product_id=req.replacement_product_id,
                      replacement_variant_id=req.replacement_variant_id,
                      reason=req.reason, actor_id=auth.user_id,
                      actor_kind=auth.actor_kind,
                      idempotency_key=req.idempotency_key)
    return {"ok": True, "order_item_id": item.get("order_item_id", "")}


@router.post("/{order_id}/reship")
async def reship(order_id: str, req: ReshipIn,
                 auth: AuthContext = Depends(_erp_operator)):
    child = await _run(erp_order_client.reship, tenant_id=auth.tenant_id,
                       order_id=order_id, order_item_id=req.order_item_id,
                       qty=req.qty, reason=req.reason,
                       actor_id=auth.user_id, actor_kind=auth.actor_kind,
                       idempotency_key=req.idempotency_key)
    return {"ok": True, "child_order_id": child.get("child_order_id", "")}
