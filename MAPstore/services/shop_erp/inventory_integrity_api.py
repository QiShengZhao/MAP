"""批次 D · D3 库存完整性 HTTP 薄封装。"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from MAPstore.runtime.auth import AuthContext, get_auth, require_role
from MAPstore.backend.domain.d3_inventory_integrity import ErpBackorder
from app.infra.db import get_db_for
from app.infra.db_bindings import ERP
from MAPstore.services.shop_erp.inventory_integrity import (
    allocate_lot_fifo, is_sellable_now, register_backorder,
    set_presale_window)
from MAPstore.services.shop_erp.stock_ops import InsufficientStockError


router = APIRouter(prefix="/v1/erp/inventory-integrity",
                   tags=["shop-erp-inventory-integrity"])
get_db_erp = get_db_for(ERP)
_erp_admin = require_role("owner", "admin", "operator", "manager",
                          "warehouse")


class PresaleIn(BaseModel):
    product_id: str
    variant_id: str = ""
    starts_at: str | None = None
    ends_at: str | None = None
    sellable: bool = True


class BackorderIn(BaseModel):
    product_id: str
    variant_id: str = ""
    qty: int = Field(gt=0)
    note: str = ""


class LotAllocateIn(BaseModel):
    product_id: str
    variant_id: str = ""
    qty: int = Field(gt=0)
    ref_id: str = ""


def _dt(value):
    if not value:
        return None
    from datetime import datetime
    return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(
        tzinfo=None)


@router.get("/sellable/{product_id}")
async def sellable(product_id: str, variant_id: str = "",
                   auth: AuthContext = Depends(get_auth),
                   db=Depends(get_db_erp)):
    return {"sellable": await is_sellable_now(
        db, tenant_id=auth.tenant_id, product_id=product_id,
        variant_id=variant_id)}


@router.put("/presale")
async def presale(req: PresaleIn, auth: AuthContext = Depends(_erp_admin),
                  db=Depends(get_db_erp)):
    row = await set_presale_window(
        db, tenant_id=auth.tenant_id, product_id=req.product_id,
        variant_id=req.variant_id, starts_at=_dt(req.starts_at),
        ends_at=_dt(req.ends_at), sellable=req.sellable)
    await db.commit()
    return {"ok": True, "id": row.id}


@router.post("/backorders")
async def backorder(req: BackorderIn, auth: AuthContext = Depends(_erp_admin),
                    db=Depends(get_db_erp)):
    row = await register_backorder(
        db, tenant_id=auth.tenant_id, product_id=req.product_id,
        variant_id=req.variant_id, qty=req.qty, note=req.note)
    await db.commit()
    return {"ok": True, "backorder_id": row.id}


@router.post("/lots/allocate")
async def lot_allocate(req: LotAllocateIn,
                       auth: AuthContext = Depends(_erp_admin),
                       db=Depends(get_db_erp)):
    try:
        allocated = await allocate_lot_fifo(
            db, tenant_id=auth.tenant_id, product_id=req.product_id,
            variant_id=req.variant_id, qty=req.qty, ref_id=req.ref_id)
    except InsufficientStockError as exc:
        raise HTTPException(409, str(exc)) from exc
    await db.commit()
    return {"allocated": allocated}
