"""ERP-owned inventory mirror; catalog stock sync is an idempotent outbox event."""
from datetime import datetime
import hashlib
import uuid
from sqlalchemy import case, select, text, update
from sqlalchemy.exc import IntegrityError
from MAPstore.backend.domain.erp_models import ErpInventory, ErpStockMovement, ErpWarehouse
from MAPstore.services.shop_erp.events import enqueue_event
from MAPstore.runtime.catalog_client import CommerceCatalogClient as CatalogClient, catalog_client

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
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        await db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 74194))"),
                         {"key": f"{tid}:{product_id}:{variant_id}"})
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
    if delta < 0 and mtype != "transfer" and not catalog_stock_is_current:
        from MAPstore.services.sale_policy import policy
        product = await catalog_client.product(tenant_id=tid, product_id=product_id, db=db)
        cfg = policy((product or {}).get("sale_policy"))
        if cfg.kind in {"digital", "subscription"}:
            raise InsufficientStockError("nonphysical products cannot be shipped")
        if cfg.lot_tracking:
            from MAPstore.services.shop_erp.inventory_integrity import allocate_lot_fifo, finish_lot_allocation
            from MAPstore.backend.domain.d3_inventory_integrity import ErpInventoryLot
            allocations = await allocate_lot_fifo(db, tenant_id=tid, product_id=product_id,
                variant_id=variant_id, qty=-delta, ref_id=movement_id,
                minimum_shelf_life_days=cfg.minimum_shelf_life_days, warehouse_id=warehouse_id)
            await finish_lot_allocation(db, tenant_id=tid, ref_id=movement_id, consume=True)
    if catalog_stock_is_current:
        new_qty = await _mirror_catalog_inventory(db, tid, warehouse_id, product_id, variant_id)
    else:
        locked_values = {}
        if mtype == "fulfill_out" and delta < 0:
            locked_values["locked_qty"] = case(
                (ErpInventory.locked_qty >= -delta, ErpInventory.locked_qty + delta), else_=0)
        available = ErpInventory.qty if mtype == "fulfill_out" else ErpInventory.qty - ErpInventory.locked_qty
        result = await db.execute(update(ErpInventory).where(
            ErpInventory.tenant_id == tid, ErpInventory.warehouse_id == warehouse_id,
            ErpInventory.product_id == product_id, ErpInventory.variant_id == variant_id,
            (available + delta) >= 0).values(
                qty=ErpInventory.qty + delta, updated_at=_now(), **locked_values).returning(ErpInventory.qty))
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
            master_reserved = 0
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
                master_reserved = int(match.get("reserved_stock", 0))
                master_stock = (int((match or {}).get("stock", 0))
                                + int((match or {}).get("reserved_stock", 0)))
            elif catalog_stock_is_current or not any_inventory:
                product = await catalog_client.product(
                    tenant_id=tid, product_id=product_id, db=db)
                if product is None:
                    raise InsufficientStockError(
                        f"product not found: {product_id}/{variant_id}")
                master_reserved = int(product.get("reserved_stock", 0))
                master_stock = (int((product or {}).get("stock", 0))
                                + int((product or {}).get("reserved_stock", 0)))
            available_master = master_stock if mtype == "fulfill_out" else master_stock - master_reserved
            if available_master + delta < 0:
                raise InsufficientStockError(f"insufficient stock: {product_id}/{variant_id}")
            new_qty = await _init_inventory(
                db, tid, warehouse_id, product_id, variant_id, delta,
                master_stock=master_stock,
                initial_locked=max(0, master_reserved + delta) if mtype == "fulfill_out" else master_reserved,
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
                          master_stock=None, catalog_stock_is_current=False, initial_locked=0):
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
        product_id=product_id, variant_id=variant_id, qty=initial_qty, locked_qty=initial_locked).on_conflict_do_update(
        index_elements=["warehouse_id", "product_id", "variant_id"],
        set_={"qty": ErpInventory.qty + conflict_delta, "updated_at": _now()})
    try:
        return int((await db.execute(stmt.returning(ErpInventory.qty))).first()[0])
    except IntegrityError as exc:
        raise InsufficientStockError(f"stock init conflict: {product_id}/{variant_id}") from exc


async def _mirror_catalog_inventory(db, tid, warehouse_id, product_id, variant_id):
    """Project current physical/held stock, so delayed order events cannot double count.

    Never overwrite an ERP movement still awaiting Catalog acknowledgement. Other
    warehouse allocations are retained; an impossible allocation fails closed.
    """
    from MAPstore.backend.domain.erp_models import ErpOutboxEvent
    pending = await db.scalar(select(ErpOutboxEvent.id).where(
        ErpOutboxEvent.tenant_id == tid,
        ErpOutboxEvent.event_type == "catalog.stock.adjust.requested",
        ErpOutboxEvent.status != "processed",
        ErpOutboxEvent.payload["product_id"].as_string() == product_id,
        ErpOutboxEvent.payload["variant_id"].as_string() == variant_id).limit(1))
    if pending:
        raise InsufficientStockError("inventory movement awaiting Catalog acknowledgement; retry")
    if variant_id:
        variants = await catalog_client.variants(tenant_id=tid, product_ids=[product_id],
                                                 include_inactive=True, db=db)
        master = next((v for v in variants if v["id"] == variant_id), None)
    else:
        master = await catalog_client.product(tenant_id=tid, product_id=product_id, db=db)
    if master is None:
        raise InsufficientStockError(f"product not found: {product_id}/{variant_id}")
    rows = (await db.scalars(select(ErpInventory).where(
        ErpInventory.tenant_id == tid, ErpInventory.product_id == product_id,
        ErpInventory.variant_id == variant_id).with_for_update())).all()
    held = int(master.get("reserved_stock", 0))
    physical = int(master.get("stock", 0)) + held
    others = [r for r in rows if r.warehouse_id != warehouse_id]
    physical -= sum(r.qty for r in others)
    held -= sum(r.locked_qty for r in others)
    if physical < 0 or held < 0 or held > physical:
        raise InsufficientStockError("Catalog stock conflicts with warehouse allocations")
    row = next((r for r in rows if r.warehouse_id == warehouse_id), None)
    if row is None:
        row = ErpInventory(tenant_id=tid, warehouse_id=warehouse_id,
                           product_id=product_id, variant_id=variant_id)
        db.add(row)
    row.qty, row.locked_qty, row.updated_at = physical, held, _now()
    await db.flush()
    return physical
