"""ERP-owned inventory mirror; catalog stock sync is an idempotent outbox event."""
from datetime import datetime
import hashlib
import uuid
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from MAPstore.backend.domain.erp_models import ErpInventory, ErpStockMovement, ErpWarehouse
from MAPstore.services.shop_erp.events import enqueue_event
from app.infra.service_client import catalog_client

class InsufficientStockError(Exception):
    pass


def _persisted_ref_id(ref_id: str) -> str:
    """Return a stable ``erp_stock_movements.ref_id`` within varchar(64).

    The order RPC line reference intentionally contains the complete order,
    operation, SKU and movement type. PostgreSQL stores ``ref_id`` as
    ``varchar(64)``, so truncating that reference would make two distinct
    lines alias. Keep short legacy references readable; for longer references
    persist the full SHA-256 digest (exactly 64 hexadecimal characters) while
    the movement UUID continues to use the original complete reference.
    """
    value = str(ref_id or "")
    if len(value) <= 64:
        return value
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _now():
    return datetime.utcnow()

async def atomic_adjust_stock(db, tid, warehouse_id, product_id, variant_id,
                              delta, mtype, reason, ref_id="", by="",
                              to_warehouse_id="", *, sync_catalog=True,
                              catalog_stock_is_current=False):
    if delta == 0:
        return 0
    movement_ref = ref_id or uuid.uuid4().hex
    # ErpStockMovement.id is VARCHAR(36).  Hash the complete business key so
    # PostgreSQL gets the same deterministic idempotency contract as SQLite
    # without overflowing the physical column.
    movement_key = (
        f"{tid}:{warehouse_id}:{product_id}:{variant_id}:{movement_ref}:{mtype}")
    movement_id = uuid.uuid5(uuid.NAMESPACE_URL, movement_key).hex
    # The deterministic movement key is the RPC idempotency contract.  A
    # retry after the first transaction committed must be a successful read,
    # not a duplicate-PK error after a second UPDATE.
    existing = await db.scalar(select(ErpStockMovement).where(
        ErpStockMovement.id == movement_id))
    if existing:
        current = await db.scalar(select(ErpInventory.qty).where(
            ErpInventory.tenant_id == tid,
            ErpInventory.warehouse_id == warehouse_id,
            ErpInventory.product_id == product_id,
            ErpInventory.variant_id == variant_id))
        return int(current or 0)
    result = await db.execute(update(ErpInventory).where(
        ErpInventory.tenant_id == tid, ErpInventory.warehouse_id == warehouse_id,
        ErpInventory.product_id == product_id, ErpInventory.variant_id == variant_id,
        (ErpInventory.qty + delta) >= 0).values(
            qty=ErpInventory.qty + delta, updated_at=_now()).returning(ErpInventory.qty))
    row = result.first()
    if row is None:
        exists = await db.scalar(select(ErpInventory.id).where(
            ErpInventory.tenant_id == tid, ErpInventory.warehouse_id == warehouse_id,
            ErpInventory.product_id == product_id, ErpInventory.variant_id == variant_id))
        if exists or delta < 0:
            if exists:
                raise InsufficientStockError(
                    f"insufficient stock: {product_id}/{variant_id}")
        master_stock = 0
        any_inventory = await db.scalar(select(ErpInventory.id).where(
            ErpInventory.tenant_id == tid,
            ErpInventory.product_id == product_id,
            ErpInventory.variant_id == variant_id).limit(1))
        if (catalog_stock_is_current or not any_inventory) and variant_id:
            variants = await catalog_client.variants(
                tenant_id=tid, product_ids=[product_id],
                include_inactive=True, db=db)
            match = next((v for v in variants if v["id"] == variant_id), None)
            if match is None:
                raise InsufficientStockError(
                    f"product not found: {product_id}/{variant_id}")
            master_stock = (int((match or {}).get("stock", 0))
                            + int((match or {}).get("reserved_stock", 0)))
        elif catalog_stock_is_current or not any_inventory:
            product = await catalog_client.product(
                tenant_id=tid, product_id=product_id, db=db)
            if product is None:
                raise InsufficientStockError(
                    f"product not found: {product_id}/{variant_id}")
            master_stock = (int((product or {}).get("stock", 0))
                            + int((product or {}).get("reserved_stock", 0)))
        if not catalog_stock_is_current and master_stock + delta < 0:
            raise InsufficientStockError(f"insufficient stock: {product_id}/{variant_id}")
        new_qty = await _init_inventory(
            db, tid, warehouse_id, product_id, variant_id, delta,
            master_stock=master_stock,
            catalog_stock_is_current=catalog_stock_is_current)
    else:
        new_qty = int(row[0])
    db.add(ErpStockMovement(id=movement_id, tenant_id=tid, type=mtype, qty=abs(delta),
                            product_id=product_id, variant_id=variant_id,
                            warehouse_id=warehouse_id, to_warehouse_id=to_warehouse_id,
                            reason=reason, ref_id=_persisted_ref_id(ref_id),
                            created_by=by))
    if sync_catalog and not catalog_client.remote:
        synced = await catalog_client.adjust_stock_delta(
            tenant_id=tid, product_id=product_id, variant_id=variant_id,
            delta=delta, reason=reason, ref_id=f"catalog-stock:{movement_id}",
            fulfill_reserved=mtype == "fulfill_out" and delta < 0,
            db=db)
        if not synced.get("ok"):
            raise InsufficientStockError(
                f"catalog stock rejected: {product_id}/{variant_id}")
    await enqueue_event(db, tenant_id=tid, event_type="inventory.adjusted",
        idempotency_key=f"inventory-adjusted:{movement_id}",
        aggregate_type="stock_movement", aggregate_id=movement_id,
        payload={"product_id": product_id, "variant_id": variant_id,
                 "delta": delta, "type": mtype,
                 "reason": reason, "ref_id": ref_id,
                 "movement_id": movement_id})
    if sync_catalog and catalog_client.remote:
        await enqueue_event(db, tenant_id=tid,
            event_type="catalog.stock.adjust.requested",
            idempotency_key=f"catalog-stock:{movement_id}",
            aggregate_type="stock_movement", aggregate_id=movement_id,
            payload={"product_id": product_id, "variant_id": variant_id,
                     "delta": delta, "reason": reason, "ref_id": ref_id,
                     "movement_id": movement_id, "pending_sync": True,
                     "fulfill_reserved": mtype == "fulfill_out" and delta < 0})
    return new_qty

async def query_available_inventory(db, auth, args):
    product_id = str(args.get("product_id") or "") or None
    q = select(ErpInventory).where(ErpInventory.tenant_id == auth.tenant_id)
    if product_id:
        q = q.where(ErpInventory.product_id == product_id)
    rows = (await db.scalars(q.order_by(ErpInventory.updated_at.desc()).limit(200))).all()
    whs = {w.id: w for w in (await db.scalars(select(ErpWarehouse).where(
        ErpWarehouse.tenant_id == auth.tenant_id))).all()}
    return {"items": [{"id": r.id, "product_id": r.product_id, "product_name": "",
        "variant_id": r.variant_id, "warehouse": whs.get(r.warehouse_id).name if r.warehouse_id in whs else "",
        "qty": r.qty, "locked_qty": r.locked_qty, "available": r.qty-r.locked_qty,
        "safety_stock": 0} for r in rows]}

async def _init_inventory(db, tid, warehouse_id, product_id, variant_id, delta,
                          master_stock=None, catalog_stock_is_current=False):
    # Checkout/cancel already changes Catalog stock before the order outbox
    # reaches ERP. The first order-side RPC must therefore mirror the current
    # Catalog snapshot, then record this movement; adding ``delta`` again would
    # double-decrement (or double-restock) an ERP row that did not exist yet.
    initial_qty = (int(master_stock or 0) if catalog_stock_is_current
                   else int(master_stock or 0) + delta)
    if initial_qty < 0:
        raise InsufficientStockError(f"insufficient stock: {product_id}/{variant_id}")
    dialect = db.bind.dialect.name if db.bind else "postgresql"
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    conflict_delta = 0 if catalog_stock_is_current else delta
    stmt = insert(ErpInventory).values(tenant_id=tid, warehouse_id=warehouse_id,
        product_id=product_id, variant_id=variant_id, qty=initial_qty).on_conflict_do_update(
        index_elements=["warehouse_id", "product_id", "variant_id"],
        set_={"qty": ErpInventory.qty + conflict_delta, "updated_at": _now()})
    try:
        return int((await db.execute(stmt.returning(ErpInventory.qty))).first()[0])
    except IntegrityError as exc:
        raise InsufficientStockError(f"stock init conflict: {product_id}/{variant_id}") from exc
