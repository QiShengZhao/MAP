"""批次 D · D3 库存完整性：预售、缺货登记、批次效期 FIFO。"""
from datetime import datetime, timedelta

from sqlalchemy import select, update, text

from MAPstore.backend.domain.d3_inventory_integrity import (
    ErpBackorder, ErpInventoryLot, ErpPresaleWindow, ErpLotAllocation)
from MAPstore.services.shop_erp.events import enqueue_event
from MAPstore.services.shop_erp.stock_ops import InsufficientStockError


def _now() -> datetime:
    return datetime.utcnow()


async def is_sellable_now(db, *, tenant_id: str, product_id: str,
                          variant_id: str = "") -> bool:
    """预售窗口内才可售；无窗口视为正常可售。"""
    row = await db.scalar(select(ErpPresaleWindow).where(
        ErpPresaleWindow.tenant_id == tenant_id,
        ErpPresaleWindow.product_id == product_id,
        ErpPresaleWindow.variant_id == variant_id))
    if row is None:
        return True
    if not row.sellable:
        return False
    now = _now()
    if row.starts_at and now < row.starts_at:
        return False
    if row.ends_at and now > row.ends_at:
        return False
    return True


async def set_presale_window(db, *, tenant_id: str, product_id: str,
                             variant_id: str = "", starts_at=None,
                             ends_at=None, sellable: bool = True):
    row = await db.scalar(select(ErpPresaleWindow).where(
        ErpPresaleWindow.tenant_id == tenant_id,
        ErpPresaleWindow.product_id == product_id,
        ErpPresaleWindow.variant_id == variant_id))
    if row is None:
        row = ErpPresaleWindow(
            tenant_id=tenant_id, product_id=product_id,
            variant_id=variant_id, starts_at=starts_at, ends_at=ends_at,
            sellable=sellable)
        db.add(row)
    else:
        row.starts_at = starts_at
        row.ends_at = ends_at
        row.sellable = sellable
    await db.flush()
    return row


async def register_backorder(db, *, tenant_id: str, product_id: str,
                             variant_id: str = "", qty: int = 1,
                             user_id: str = "", note: str = "",
                             idempotency_key: str = "") -> ErpBackorder:
    if qty <= 0:
        raise ValueError("backorder qty must be positive")
    row = ErpBackorder(
        tenant_id=tenant_id, product_id=product_id, variant_id=variant_id,
        qty=qty, user_id=user_id, note=note)
    db.add(row)
    await db.flush()
    await enqueue_event(
        db, tenant_id=tenant_id, event_type="inventory.backorder",
        idempotency_key=idempotency_key or f"backorder:{row.id}",
        aggregate_type="erp_backorders", aggregate_id=row.id,
        payload={"tenant_id": tenant_id, "backorder_id": row.id,
                 "product_id": product_id, "variant_id": variant_id,
                 "qty": qty})
    return row


async def allocate_lot_fifo(db, *, tenant_id: str, product_id: str,
                            variant_id: str, qty: int,
                            ref_id: str = "", minimum_shelf_life_days: int = 0, warehouse_id: str = "") -> list[dict]:
    """按最早到期优先分配批次，返回 [{lot_id, qty}]。"""
    if qty <= 0:
        raise ValueError("allocate qty must be positive")
    if not ref_id or len(ref_id) > 128:
        raise ValueError("lot allocation requires a stable reference up to 128 characters")
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        await db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 74194))"),
            {"key": f"{tenant_id}:{product_id}:{variant_id}"})
    existing = await db.scalar(select(ErpLotAllocation).where(
        ErpLotAllocation.tenant_id == tenant_id, ErpLotAllocation.ref_id == ref_id).with_for_update())
    if existing:
        if (existing.product_id, existing.variant_id, existing.warehouse_id, existing.qty) != (product_id, variant_id, warehouse_id, qty):
            raise ValueError("lot allocation reference reused with different data")
        return list(existing.rows)
    lots = (await db.scalars(select(ErpInventoryLot).where(
        ErpInventoryLot.tenant_id == tenant_id,
        ErpInventoryLot.product_id == product_id,
        ErpInventoryLot.variant_id == variant_id,
        ErpInventoryLot.warehouse_id == warehouse_id,
        ErpInventoryLot.qty - ErpInventoryLot.locked_qty > 0,
        ErpInventoryLot.expires_at > _now() + timedelta(days=minimum_shelf_life_days))
        .order_by(ErpInventoryLot.expires_at.is_(None),
                  ErpInventoryLot.expires_at,
                  ErpInventoryLot.received_at).with_for_update())).all()
    if sum(lot.qty - lot.locked_qty for lot in lots) < qty:
        raise InsufficientStockError(f"insufficient unexpired lot stock: {product_id}/{variant_id}")
    remaining = qty
    allocated: list[dict] = []
    for lot in lots:
        if remaining <= 0:
            break
        avail = lot.qty - lot.locked_qty
        take = min(avail, remaining)
        res = await db.execute(
            update(ErpInventoryLot)
            .where(ErpInventoryLot.id == lot.id,
                   ErpInventoryLot.qty - ErpInventoryLot.locked_qty >= take)
            .values(locked_qty=ErpInventoryLot.locked_qty + take))
        if res.rowcount == 0:
            continue
        allocated.append({"lot_id": lot.id, "qty": take})
        remaining -= take
    if remaining:
        raise InsufficientStockError(
            f"insufficient lot stock: {product_id}/{variant_id}")
    db.add(ErpLotAllocation(tenant_id=tenant_id, ref_id=ref_id, product_id=product_id,
        variant_id=variant_id, warehouse_id=warehouse_id, qty=qty, rows=allocated))
    for item in allocated:
        await enqueue_event(
            db, tenant_id=tenant_id, event_type="inventory.lot.allocated",
            idempotency_key=f"lot:{item['lot_id']}:{ref_id}",
            aggregate_type="erp_inventory_lots", aggregate_id=item["lot_id"],
            payload={"tenant_id": tenant_id, "product_id": product_id,
                     "variant_id": variant_id, "lot_id": item["lot_id"],
                     "qty": item["qty"], "ref_id": ref_id})
    return allocated


async def finish_lot_allocation(db, *, tenant_id, ref_id, consume=False):
    row = await db.scalar(select(ErpLotAllocation).where(ErpLotAllocation.tenant_id == tenant_id,
        ErpLotAllocation.ref_id == ref_id).with_for_update())
    if not row:
        raise ValueError('lot allocation not found')
    target = 'consumed' if consume else 'released'
    if row.state == target:
        return
    if row.state != 'allocated':
        raise ValueError('lot allocation is already finalized')
    for part in row.rows:
        values = {'locked_qty': ErpInventoryLot.locked_qty - part['qty']}
        if consume:
            values['qty'] = ErpInventoryLot.qty - part['qty']
        changed = await db.execute(update(ErpInventoryLot).where(ErpInventoryLot.id == part['lot_id'],
            ErpInventoryLot.tenant_id == tenant_id, ErpInventoryLot.locked_qty >= part['qty'],
            ErpInventoryLot.qty >= part['qty']).values(**values))
        if changed.rowcount != 1:
            raise InsufficientStockError('lot allocation balance mismatch')
    row.state = target
    await db.flush()
