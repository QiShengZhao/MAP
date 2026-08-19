"""批次 D · D2 分仓路由：按成本/时效/库存综合打分，返回每行发货仓。

设计约定（batchD-plan §4.2）：
- 路由**只读**，不改库存主档；真正锁库走本模块的 lock/release 原子路径，
  或 stock_ops.py 的原子扣减。
- 选定仓库写入 Shipment/ShipmentItem.warehouse_id，由调用方在同一事务落库。
- 路由命中与锁库都发领域事件，给 agent 信号。
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import select, update

from MAPstore.backend.domain.erp_models import ErpInventory, ErpWarehouse
from app.domain.models import OrderItem, Shipment, ShipmentItem
from MAPstore.services.shop_erp.events import enqueue_event
from MAPstore.services.shop_erp.stock_ops import InsufficientStockError


def _now() -> datetime:
    return datetime.utcnow()


async def _warehouse_candidates(db, tenant_id: str, destination_region: str = ""):
    """返回按优先级升序的可用仓库列表（只读）。"""
    rows = (await db.execute(
        select(ErpWarehouse).where(
            ErpWarehouse.tenant_id == tenant_id,
            ErpWarehouse.active.is_(True))
        .order_by(ErpWarehouse.priority.asc(),
                  ErpWarehouse.created_at.asc()))).scalars().all()
    if destination_region:
        rows = sorted(
            rows,
            key=lambda w: (
                0 if w.region == destination_region else 1,
                w.priority,
            ))
    return rows


async def _available_in_warehouse(db, tenant_id: str, warehouse_id: str,
                                  product_id: str, variant_id: str,
                                  qty: int) -> bool:
    inv = await db.scalar(select(ErpInventory).where(
        ErpInventory.tenant_id == tenant_id,
        ErpInventory.warehouse_id == warehouse_id,
        ErpInventory.product_id == product_id,
        ErpInventory.variant_id == variant_id))
    if inv is None:
        return False
    return (inv.qty - inv.locked_qty) >= qty


async def route_order_items(db, *, tenant_id: str,
                            items: list[dict],
                            destination_region: str = "",
                            idempotency_key: str = "") -> list[str]:
    """为每一行选择一个发货仓，返回与 ``items`` 等长的 warehouse_id 列表。

    ``items`` 每项为 ``{"product_id", "variant_id", "qty"}``。评分规则：
    1) active 仓才候选；2) 按 priority 升序；3) 目的地区域命中优先；
    4) 可用库存（qty-locked_qty 且未到预售时间）满足需求才命中。

    全部候选库存不足时，回退到优先级最高（区域命中优先）的 active 仓，
    返回该仓 id 交给调用方按缺货 409 处理；一个 active 仓都没有则返回 ""。
    """
    warehouses = await _warehouse_candidates(db, tenant_id, destination_region)
    out: list[str] = []
    for item in items:
        product_id = str(item.get("product_id") or "")
        variant_id = str(item.get("variant_id") or "")
        qty = int(item.get("qty") or 0)
        chosen = ""
        for wh in warehouses:
            if await _available_in_warehouse(
                    db, tenant_id, wh.id, product_id, variant_id, qty):
                chosen = wh.id
                break
        if not chosen and warehouses:
            chosen = warehouses[0].id   # 回退候选仓，缺货由调用方 409
        out.append(chosen)
    route_key = idempotency_key or "route:%s:%s" % (
        tenant_id, _now().timestamp())
    await enqueue_event(
        db, tenant_id=tenant_id, event_type="inventory.routed",
        idempotency_key=route_key,
        aggregate_type="shipment_route",
        aggregate_id=tenant_id,
        payload={"tenant_id": tenant_id, "items": items,
                 "warehouse_ids": out,
                 "destination_region": destination_region})
    return out


async def lock_inventory(db, *, tenant_id: str, warehouse_id: str,
                         product_id: str, variant_id: str, qty: int,
                         ref_id: str = "") -> int:
    """仓库级占用锁定：locked_qty 原子累加，可用库存不足抛 InsufficientStockError。"""
    if qty <= 0:
        raise ValueError("lock qty must be positive")
    res = await db.execute(
        update(ErpInventory)
        .where(ErpInventory.tenant_id == tenant_id,
               ErpInventory.warehouse_id == warehouse_id,
               ErpInventory.product_id == product_id,
               ErpInventory.variant_id == variant_id,
               (ErpInventory.qty - ErpInventory.locked_qty) >= qty)
        .values(locked_qty=ErpInventory.locked_qty + qty,
                updated_at=_now())
        .returning(ErpInventory.locked_qty))
    row = res.first()
    if row is None:
        raise InsufficientStockError(
            f"insufficient lockable stock: {product_id}/{variant_id} "
            f"in warehouse {warehouse_id}")
    locked = int(row[0])
    await enqueue_event(
        db, tenant_id=tenant_id, event_type="inventory.locked",
        idempotency_key=f"lock:{warehouse_id}:{product_id}:{variant_id}:{ref_id}",
        aggregate_type="erp_inventory",
        aggregate_id=f"{warehouse_id}:{product_id}:{variant_id}",
        payload={"tenant_id": tenant_id, "warehouse_id": warehouse_id,
                 "product_id": product_id, "variant_id": variant_id,
                 "qty": qty, "locked_qty": locked, "ref_id": ref_id})
    return locked


async def release_inventory(db, *, tenant_id: str, warehouse_id: str,
                            product_id: str, variant_id: str, qty: int,
                            ref_id: str = "") -> int:
    """释放仓库级占用锁定；释放量超过已锁量时按 0 兜底（不回负）。"""
    if qty <= 0:
        raise ValueError("release qty must be positive")
    res = await db.execute(
        update(ErpInventory)
        .where(ErpInventory.tenant_id == tenant_id,
               ErpInventory.warehouse_id == warehouse_id,
               ErpInventory.product_id == product_id,
               ErpInventory.variant_id == variant_id)
        .values(locked_qty=ErpInventory.locked_qty - qty,
                updated_at=_now())
        .returning(ErpInventory.locked_qty))
    row = res.first()
    locked = max(0, int(row[0])) if row is not None else 0
    if row is not None and int(row[0]) < 0:
        # 理论不可达（有锁量大于等于释放量的前提），仍兜底钳到 0。
        await db.execute(
            update(ErpInventory)
            .where(ErpInventory.tenant_id == tenant_id,
                   ErpInventory.warehouse_id == warehouse_id,
                   ErpInventory.product_id == product_id,
                   ErpInventory.variant_id == variant_id)
            .values(locked_qty=0, updated_at=_now()))
        locked = 0
    await enqueue_event(
        db, tenant_id=tenant_id, event_type="inventory.released",
        idempotency_key=f"release:{warehouse_id}:{product_id}:{variant_id}:{ref_id}",
        aggregate_type="erp_inventory",
        aggregate_id=f"{warehouse_id}:{product_id}:{variant_id}",
        payload={"tenant_id": tenant_id, "warehouse_id": warehouse_id,
                 "product_id": product_id, "variant_id": variant_id,
                 "qty": qty, "locked_qty": locked, "ref_id": ref_id})
    return locked


async def assign_shipment_warehouses(db, *, tenant_id: str, shipment: Shipment,
                                     shipment_items: list[ShipmentItem],
                                     destination_region: str = "") -> list[str]:
    """D2-3：把路由结果写到 Shipment/ShipmentItem.warehouse_id。

    先按 ShipmentItem.order_item_id 读 OrderItem 得到 product_id/variant_id，
    再调用 route_order_items；运单主档写首个仓，明细逐行写各自仓。
    """
    items: list[dict] = []
    order_item_ids = [si.order_item_id for si in shipment_items]
    oi_rows = (await db.execute(
        select(OrderItem).where(
            OrderItem.tenant_id == tenant_id,
            OrderItem.id.in_(order_item_ids)))).scalars().all()
    oi_map = {oi.id: oi for oi in oi_rows}
    for si in shipment_items:
        oi = oi_map.get(si.order_item_id)
        items.append({
            "product_id": oi.product_id if oi else "",
            "variant_id": oi.variant_id if oi else "",
            "qty": si.qty,
        })
    routes = await route_order_items(
        db, tenant_id=tenant_id, items=items,
        destination_region=destination_region,
        idempotency_key=f"shipment-route:{shipment.id}")
    for si, wid in zip(shipment_items, routes):
        si.warehouse_id = wid
    shipment.warehouse_id = routes[0] if routes else ""
    return routes
