"""Narrow internal inventory RPC owned by ``shop-erp``.

The order service must never import ERP ORM models or use an ERP session.  This
router is the write boundary for order reservations/releases: it validates the
tenant and line idempotency key, applies all lines in one ERP transaction, and
returns value DTOs only.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from MAPstore.core.config import settings
from MAPstore.core.database import get_db_for
from MAPstore.core.db_bindings import ERP
from MAPstore.backend.domain.erp_models import ErpWarehouse
from MAPstore.services.shop_erp.stock_ops import InsufficientStockError, atomic_adjust_stock


router = APIRouter(prefix="/internal/erp/inventory", tags=["internal-erp-inventory"])
get_db_erp = get_db_for(ERP)


def verify_internal(request: Request,
                    x_internal_token: str = Header(default="")) -> None:
    from MAPstore.core.service_credentials import require_commerce_service_request
    require_commerce_service_request(request, x_internal_token)


class InventoryLineIn(BaseModel):
    product_id: str = Field(min_length=1, max_length=36)
    variant_id: str = Field(default="", max_length=36)
    delta: int = Field(ne=0)
    line_ref: str = Field(min_length=1, max_length=160)


class InventoryAdjustIn(BaseModel):
    tenant_id: str = Field(min_length=1, max_length=36)
    order_id: str = Field(min_length=1, max_length=64)
    operation_key: str = Field(min_length=1, max_length=96)
    mtype: str = Field(pattern=r"^(order|restock)$")
    reason: str = Field(default="", max_length=128)
    lines: list[InventoryLineIn] = Field(min_length=1, max_length=200)


@router.post("/adjust", dependencies=[Depends(verify_internal)])
async def adjust_inventory(req: InventoryAdjustIn, db=Depends(get_db_erp)):
    """Apply order reservation/release in the ERP-owned transaction.

    ``line_ref`` is supplied by the order aggregate as
    ``order_id:product_id:variant_id:mtype``.  ``atomic_adjust_stock`` embeds it
    in the movement key, so retries are idempotent and never double-decrement.
    """
    # The line reference is deliberately constrained to this order.  This
    # prevents an internal caller with a valid token from smuggling a movement
    # for another aggregate into this endpoint.
    for line in req.lines:
        if not line.line_ref.startswith(f"{req.order_id}:"):
            raise HTTPException(422, "line_ref must belong to order_id")
    warehouse_id = await db.scalar(select(ErpWarehouse.id).where(
        ErpWarehouse.tenant_id == req.tenant_id,
        ErpWarehouse.is_default.is_(True),
        ErpWarehouse.active.is_(True)))
    # The old no-op response made an ORDER outbox row ``sent`` even though no
    # ERP inventory or movement was written. That is a false success at the
    # payment boundary. A first order may bootstrap the neutral platform
    # fulfillment warehouse; the inventory mirror is initialized from the
    # already-committed Catalog snapshot below, so no stock is fabricated.
    if not warehouse_id:
        warehouse = ErpWarehouse(
            tenant_id=req.tenant_id,
            name="Platform cross-border fulfillment",
            code="DEFAULT",
            region="US",
            is_default=True,
            active=True,
        )
        db.add(warehouse)
        await db.flush()
        warehouse_id = warehouse.id
    try:
        out = []
        for line in req.lines:
            qty = await atomic_adjust_stock(
                db,
                req.tenant_id,
                warehouse_id,
                line.product_id,
                line.variant_id,
                line.delta,
                req.mtype,
                req.reason,
                ref_id=line.line_ref,
                catalog_stock_is_current=True,
                sync_catalog=False,
            )
            out.append({"product_id": line.product_id,
                        "variant_id": line.variant_id,
                        "new_qty": qty,
                        "line_ref": line.line_ref})
        await db.commit()
    except InsufficientStockError as exc:
        await db.rollback()
        raise HTTPException(409, str(exc)) from exc
    except Exception:
        await db.rollback()
        raise
    return {"ok": True, "order_id": req.order_id, "mtype": req.mtype,
            "items": out}
