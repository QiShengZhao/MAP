"""ERP 原子库存操作 —— 并发安全的核心模块。

设计（方案 A：原子 UPDATE + 单事务重构）：
- 库存增减全部通过单条原子 SQL
  （UPDATE erp_inventory SET qty = qty + :delta WHERE qty + :delta >= 0
  RETURNING qty）完成，由数据库保证并发安全，杜绝读-改-写丢失更新
  与首次建仓竞态。
- 超卖防护由 WHERE 条件承担：影响 0 行即拒绝（抛 InsufficientStockError），
  调用方整体回滚，不再静默截断库存。
- 首次建仓用 INSERT ... ON CONFLICT DO UPDATE（冲突时在已有行上叠加
  delta），消除并发建仓竞态。
- 主档（Product / ProductVariant.stock）同样用原子 UPDATE 同步，
  与多仓库存要么一起成功要么一起回滚。
- 多仓操作（调拨/发货）由调用方按 (warehouse_id, product_id, variant_id)
  排序后依次执行，避免并发死锁。
"""
import logging
from datetime import datetime

from sqlalchemy import case, select, update
from sqlalchemy.exc import IntegrityError

from MAPstore.backend.domain.erp_models import ErpInventory, ErpStockMovement, ErpWarehouse
from app.domain.models import Product, ProductVariant, uid
from MAPstore.services.shop_erp.events import enqueue_event

log = logging.getLogger("api.shop.erp.stock_ops")


class InsufficientStockError(Exception):
    """库存不足：扣减后库存为负（超卖拒绝，由调用方回滚）。"""


def _now() -> datetime:
    return datetime.utcnow()


async def atomic_adjust_stock(db, tid: str, warehouse_id: str,
                              product_id: str, variant_id: str, delta: int,
                              mtype: str, reason: str, ref_id: str = "",
                              by: str = "",
                              to_warehouse_id: str = "") -> int:
    """原子调整库存并同步主档总库存，返回调整后的仓库库存。

    任何库存不足 / 建仓冲突都抛 InsufficientStockError，由调用方回滚。
    """
    if delta == 0:
        return 0
    # 不允许库存接口凭空创建不存在的商品/规格；否则正向入库会先建
    # erp_inventory，随后主档 UPDATE 影响 0 行，留下无法售卖的幽灵库存。
    if variant_id:
        master_query = select(ProductVariant.stock).where(
            ProductVariant.tenant_id == tid,
            ProductVariant.id == variant_id,
            ProductVariant.product_id == product_id)
    else:
        master_query = select(Product.stock).where(
            Product.tenant_id == tid, Product.id == product_id)
    master = await db.scalar(master_query)
    if master is None:
        raise InsufficientStockError(
            f"product not found: {product_id}/{variant_id}")
    # 1) 原子增减仓库库存（超卖防护内嵌在 WHERE）
    updated = await db.execute(
        update(ErpInventory)
        .where(ErpInventory.tenant_id == tid,
               ErpInventory.warehouse_id == warehouse_id,
               ErpInventory.product_id == product_id,
               ErpInventory.variant_id == variant_id,
               (ErpInventory.qty + delta) >= 0)
        .values(qty=ErpInventory.qty + delta, updated_at=_now())
        .returning(ErpInventory.qty))
    row = updated.first()
    if row is not None:
        new_qty = int(row[0])
    else:
        # 0 行命中：记录不存在（首次建仓）或 超卖
        exists = await db.scalar(
            select(ErpInventory.id).where(
                ErpInventory.tenant_id == tid,
                ErpInventory.warehouse_id == warehouse_id,
                ErpInventory.product_id == product_id,
                ErpInventory.variant_id == variant_id))
        if exists:
            raise InsufficientStockError(
                f"insufficient stock: {product_id}/{variant_id} "
                f"in warehouse {warehouse_id}")
        # 首次建仓时锁住主档，避免两个新仓同时把同一份主档库存当作
        # 各自的起始库存。SQLite 没有 SELECT FOR UPDATE，使用无变化
        # UPDATE 获得写锁；Postgres 额外使用行锁。
        if variant_id:
            lock_stmt = update(ProductVariant).where(
                ProductVariant.tenant_id == tid,
                ProductVariant.id == variant_id,
                ProductVariant.product_id == product_id)
            await db.execute(lock_stmt.values(stock=ProductVariant.stock))
            locked_master = (await db.execute(select(
                ProductVariant.stock, ProductVariant.reserved_stock).where(
                ProductVariant.tenant_id == tid,
                ProductVariant.id == variant_id,
                ProductVariant.product_id == product_id).with_for_update())).first()
        else:
            lock_stmt = update(Product).where(
                Product.tenant_id == tid, Product.id == product_id)
            await db.execute(lock_stmt.values(stock=Product.stock))
            locked_master = (await db.execute(select(
                Product.stock, Product.reserved_stock).where(
                Product.tenant_id == tid,
                Product.id == product_id).with_for_update())).first()
        if locked_master is None:
            raise InsufficientStockError(
                f"product not found: {product_id}/{variant_id}")
        master_stock = int(locked_master[0] or 0) + int(locked_master[1] or 0)
        new_qty = await _init_inventory(
            db, tid, warehouse_id, product_id, variant_id, delta,
            master_stock=master_stock)
    # 2) 同步主档总库存（同样防超卖：扣减不足即整体回滚）
    if mtype == "fulfill_out" and delta < 0:
        qty = -delta
        if variant_id:
            release = case(
                (ProductVariant.reserved_stock >= qty, 0),
                else_=qty - ProductVariant.reserved_stock)
            reserved = case(
                (ProductVariant.reserved_stock >= qty,
                 ProductVariant.reserved_stock - qty),
                else_=0)
            res = await db.execute(
                update(ProductVariant)
                .where(ProductVariant.tenant_id == tid,
                       ProductVariant.id == variant_id,
                       ProductVariant.product_id == product_id,
                       ProductVariant.stock >= release)
                .values(stock=ProductVariant.stock - release,
                        reserved_stock=reserved))
        else:
            release = case(
                (Product.reserved_stock >= qty, 0),
                else_=qty - Product.reserved_stock)
            reserved = case(
                (Product.reserved_stock >= qty,
                 Product.reserved_stock - qty),
                else_=0)
            res = await db.execute(
                update(Product)
                .where(Product.tenant_id == tid, Product.id == product_id,
                       Product.stock >= release)
                .values(stock=Product.stock - release,
                        reserved_stock=reserved))
    elif variant_id:
        res = await db.execute(
            update(ProductVariant)
            .where(ProductVariant.tenant_id == tid,
                   ProductVariant.id == variant_id,
                   (ProductVariant.stock + delta) >= 0)
            .values(stock=ProductVariant.stock + delta))
    else:
        res = await db.execute(
            update(Product)
            .where(Product.tenant_id == tid, Product.id == product_id,
                   (Product.stock + delta) >= 0)
            .values(stock=Product.stock + delta))
    if res.rowcount == 0 and delta < 0:
        raise InsufficientStockError(
            f"insufficient master stock: {product_id}/{variant_id}")
    # 3) 写流水（全量审计）
    movement_id = uid()
    db.add(ErpStockMovement(
        id=movement_id, tenant_id=tid, type=mtype, qty=abs(delta),
        product_id=product_id, variant_id=variant_id,
        warehouse_id=warehouse_id, to_warehouse_id=to_warehouse_id,
        reason=reason, ref_id=ref_id, created_by=by))
    await enqueue_event(
        db, tenant_id=tid, event_type="inventory.adjusted",
        idempotency_key=f"inventory-movement:{movement_id}",
        aggregate_type="stock_movement", aggregate_id=movement_id,
        payload={"movement_id": movement_id, "type": mtype,
                 "product_id": product_id, "variant_id": variant_id,
                 "warehouse_id": warehouse_id, "delta": delta,
                 "new_qty": new_qty, "ref_id": ref_id})
    return new_qty


async def query_available_inventory(db, auth, args: dict) -> dict:
    """按仓库聚合的可用/预占库存查询（只读）。

    旧执行体：``MAPstore/services/shop_erp/mcp_server.py:_handle_tool`` 里
    ``name == "inventory.get_available"`` 分支的内联查询——批次 F 收尾把
    它原样搬到这里（委托，不是复制两份），``mcp_server.py`` 改为调用本
    函数；统一注册表的 ``commerce.inventory.get_available`` handler
    （``backend/app/packs/commerce/erp_handlers.py``）同样委托本函数，
    两处消费方共享同一个查询实现，不会再各自维护一份、悄悄漂移。
    """
    product_id = str(args.get("product_id") or "") or None
    keyword = str(args.get("keyword") or "").strip() or None
    low_only = bool(args.get("low_stock_only"))
    q = select(ErpInventory).where(ErpInventory.tenant_id == auth.tenant_id)
    if keyword or low_only:
        q = q.join(Product, Product.id == ErpInventory.product_id)
    if product_id:
        q = q.where(ErpInventory.product_id == product_id)
    if keyword:
        q = q.where(Product.name.ilike(f"%{keyword}%"))
    if low_only:
        q = q.where((ErpInventory.qty - ErpInventory.locked_qty)
                    <= Product.safety_stock)
    rows = (await db.scalars(
        q.order_by(ErpInventory.updated_at.desc()).limit(200))).all()
    warehouses = {w.id: w for w in (await db.scalars(select(
        ErpWarehouse).where(
            ErpWarehouse.tenant_id == auth.tenant_id))).all()}
    products = {p.id: p for p in (await db.scalars(select(Product).where(
        Product.tenant_id == auth.tenant_id,
        Product.id.in_([r.product_id for r in rows])))).all()}
    return {"items": [{
        "id": r.id, "product_id": r.product_id,
        "product_name": products.get(r.product_id).name
        if r.product_id in products else "",
        "variant_id": r.variant_id,
        "warehouse": warehouses.get(r.warehouse_id).name
        if r.warehouse_id in warehouses else "",
        "qty": r.qty, "locked_qty": r.locked_qty,
        "available": r.qty - r.locked_qty,
        "safety_stock": products.get(r.product_id).safety_stock
        if r.product_id in products else 0,
    } for r in rows]}


async def _init_inventory(db, tid: str, warehouse_id: str, product_id: str,
                           variant_id: str, delta: int,
                           master_stock: int | None = None) -> int:
    """首次建仓；只有首个仓继承主档存量，后续仓从零开始累加。"""
    if master_stock is None:
        if variant_id:
            row = (await db.execute(select(
                ProductVariant.stock, ProductVariant.reserved_stock).where(
                ProductVariant.tenant_id == tid,
                ProductVariant.id == variant_id,
                ProductVariant.product_id == product_id))).first()
        else:
            row = (await db.execute(select(
                Product.stock, Product.reserved_stock).where(
                Product.tenant_id == tid, Product.id == product_id))).first()
        master_stock = ((int(row[0] or 0) + int(row[1] or 0))
                        if row else 0)
    has_inventory = await db.scalar(select(ErpInventory.id).where(
        ErpInventory.tenant_id == tid,
        ErpInventory.product_id == product_id,
        ErpInventory.variant_id == variant_id).limit(1))
    cur = 0 if has_inventory else int(master_stock or 0)
    if cur + delta < 0:
        raise InsufficientStockError(
            f"insufficient stock: {product_id}/{variant_id}")
    bind = db.bind.dialect.name if db.bind else "postgresql"
    if bind == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as pg_insert
        stmt_cls = pg_insert
    else:
        from sqlalchemy.dialects.sqlite import insert as sqlite_insert
        stmt_cls = sqlite_insert
    stmt = (
        stmt_cls(ErpInventory)
        .values(tenant_id=tid, warehouse_id=warehouse_id,
                product_id=product_id, variant_id=variant_id,
                qty=cur + delta)
        .on_conflict_do_update(
            # 须匹配 ErpInventory 唯一约束 (warehouse_id, product_id, variant_id)
            # —— 注意：约束不含 tenant_id（模型与迁移 0030 现状）
            index_elements=["warehouse_id", "product_id", "variant_id"],
            set_={"qty": ErpInventory.qty + delta,
                  "updated_at": _now()}))
    try:
        res = await db.execute(stmt.returning(ErpInventory.qty))
        return int(res.first()[0])
    except IntegrityError:
        # 兜底（理论不可达，ON CONFLICT 已覆盖）
        raise InsufficientStockError(
            f"stock init conflict: {product_id}/{variant_id}")
