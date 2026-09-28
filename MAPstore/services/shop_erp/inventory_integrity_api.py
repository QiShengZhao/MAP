"""批次 D · D3 库存完整性 HTTP 薄封装。"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from MAPstore.runtime.auth import AuthContext, get_auth, require_role
from MAPstore.backend.domain.d3_inventory_integrity import ErpBackorder
from MAPstore.core.database import get_db_for
from MAPstore.core.db_bindings import ERP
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
    warehouse_id: str = ""
    product_id: str
    variant_id: str = ""
    qty: int = Field(gt=0)
    ref_id: str = Field(min_length=1, max_length=128)


def _dt(value):
    if not value:
        return None
    from datetime import datetime, timezone
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.astimezone(timezone.utc).replace(tzinfo=None) if parsed.tzinfo else parsed
    except ValueError:
        raise HTTPException(422, 'invalid date/time') from None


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
            variant_id=req.variant_id, qty=req.qty, ref_id=req.ref_id, warehouse_id=req.warehouse_id)
    except (InsufficientStockError, ValueError) as exc:
        raise HTTPException(409, str(exc)) from exc
    await db.commit()
    return {"allocated": allocated}


class LotReceiptIn(BaseModel):
    existing_stock: bool = False
    product_id: str
    variant_id: str = ''
    warehouse_id: str
    lot_no: str = Field(min_length=1, max_length=64)
    qty: int = Field(gt=0, le=1_000_000)
    expires_at: str


@router.get('/lots')
async def list_lots(product_id: str, auth: AuthContext = Depends(get_auth), db=Depends(get_db_erp)):
    from MAPstore.backend.domain.d3_inventory_integrity import ErpInventoryLot
    rows = (await db.scalars(select(ErpInventoryLot).where(ErpInventoryLot.tenant_id == auth.tenant_id,
        ErpInventoryLot.product_id == product_id).order_by(ErpInventoryLot.expires_at).limit(500))).all()
    return {'lots':[{'id':r.id, 'lot_no':r.source_lot_no or r.lot_no, 'receipt_no':r.lot_no,
        'warehouse_id':r.warehouse_id, 'variant_id':r.variant_id, 'qty':r.qty, 'locked_qty':r.locked_qty,
        'expires_at':r.expires_at.isoformat() if r.expires_at else None} for r in rows]}


@router.post('/lots/receive')
async def receive_lot(req: LotReceiptIn, auth: AuthContext = Depends(_erp_admin), db=Depends(get_db_erp)):
    from datetime import datetime
    from MAPstore.backend.domain.d3_inventory_integrity import ErpInventoryLot
    from MAPstore.services.shop_erp.api import _product_or_404, _require_active_warehouse
    from MAPstore.services.shop_erp.stock_ops import atomic_adjust_stock
    from MAPstore.runtime.catalog_client import CommerceCatalogClient as CatalogClient, catalog_client
    from MAPstore.services.sale_policy import policy
    product = await _product_or_404(db, auth.tenant_id, req.product_id)
    if not policy(product.get('sale_policy')).lot_tracking:
        raise HTTPException(422, 'enable batch tracking on the product first')
    await _require_active_warehouse(db, auth.tenant_id, req.warehouse_id)
    variants = await catalog_client.variants(tenant_id=auth.tenant_id, product_ids=[req.product_id], include_inactive=True, db=db)
    if variants and not any(v['id'] == req.variant_id for v in variants) or req.variant_id and not variants:
        raise HTTPException(422, 'select the exact product SKU')
    expiry = _dt(req.expires_at)
    if not expiry or expiry <= datetime.utcnow():
        raise HTTPException(422, 'receipt requires a future expiry date')
    if db.bind is not None and db.bind.dialect.name == 'postgresql':
        from sqlalchemy import text
        await db.execute(text('SELECT pg_advisory_xact_lock(hashtextextended(:key, 74194))'),
            {'key': f'{auth.tenant_id}:{req.product_id}:{req.variant_id}'})
    existing = await db.scalar(select(ErpInventoryLot).where(ErpInventoryLot.tenant_id == auth.tenant_id,
        ErpInventoryLot.lot_no == req.lot_no).with_for_update())
    if existing:
        if (existing.product_id,existing.variant_id,existing.warehouse_id,existing.received_qty,existing.expires_at) != (req.product_id,req.variant_id,req.warehouse_id,req.qty,expiry):
            raise HTTPException(409, 'lot receipt number already has different data')
        return {'ok':True, 'id':existing.id, 'deduplicated':True}
    lot = ErpInventoryLot(tenant_id=auth.tenant_id, product_id=req.product_id, variant_id=req.variant_id,
        warehouse_id=req.warehouse_id, lot_no=req.lot_no, source_lot_no=req.lot_no,
        qty=req.qty, received_qty=req.qty, expires_at=expiry)
    db.add(lot)
    await db.flush()
    if req.existing_stock:
        from sqlalchemy import func
        from MAPstore.backend.domain.erp_models import ErpInventory
        physical = await db.scalar(select(ErpInventory.qty).where(ErpInventory.tenant_id == auth.tenant_id,
            ErpInventory.warehouse_id == req.warehouse_id, ErpInventory.product_id == req.product_id,
            ErpInventory.variant_id == req.variant_id).with_for_update())
        assigned = await db.scalar(select(func.coalesce(func.sum(ErpInventoryLot.qty), 0)).where(
            ErpInventoryLot.tenant_id == auth.tenant_id, ErpInventoryLot.product_id == req.product_id,
            ErpInventoryLot.variant_id == req.variant_id, ErpInventoryLot.warehouse_id == req.warehouse_id))
        if int(assigned) > int(physical or 0):
            raise HTTPException(409, 'batch quantities exceed existing physical inventory')
    else:
        await atomic_adjust_stock(db, auth.tenant_id, req.warehouse_id, req.product_id, req.variant_id,
            req.qty, 'in', 'batch receipt', ref_id=f'lot-receipt:{lot.id}', by=auth.user_id)
    await db.commit()
    return {'ok':True,'id':lot.id}


@router.post('/lots/allocations/{ref_id}/release')
async def release_lot_allocation(ref_id: str, auth: AuthContext = Depends(_erp_admin), db=Depends(get_db_erp)):
    from MAPstore.services.shop_erp.inventory_integrity import finish_lot_allocation
    try:
        await finish_lot_allocation(db, tenant_id=auth.tenant_id, ref_id=ref_id)
    except (ValueError, InsufficientStockError) as exc:
        raise HTTPException(409, str(exc)) from exc
    await db.commit()
    return {'ok':True}
