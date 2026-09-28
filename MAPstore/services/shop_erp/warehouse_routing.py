"""批次 D · D2 分仓路由：按成本/时效/库存综合打分，返回每行发货仓。

设计约定（batchD-plan §4.2）：
- 路由**只读**，不改库存主档；真正锁库走本模块的 lock/release 原子路径，
  或 stock_ops.py 的原子扣减。
- 选定仓库写入订单服务返回的 shipment/item DTO，由订单 RPC 在自己的事务落库。
- 路由命中与锁库都发领域事件，给 agent 信号。
"""
from __future__ import annotations

from datetime import datetime

from collections.abc import Mapping

from sqlalchemy import select, update

from MAPstore.backend.domain.erp_models import ErpInventory, ErpWarehouse
from MAPstore.runtime.catalog_client import CommerceCatalogClient as CatalogClient, catalog_client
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


async def route_fulfillment_package(
        db, *, tenant_id: str, items: list[dict],
        destination_region: str = "", required_warehouse_id: str = "",
        idempotency_key: str = "") -> str:
    """Choose one active warehouse that can fulfil the whole package.

    A shipment saga currently represents one physical parcel and one tracking
    number, so assigning each line to a different warehouse would create a
    shipment that cannot exist operationally.  This package-level router first
    aggregates repeated SKU lines, then selects the first region/priority
    candidate with enough *available* stock for every SKU.  A rule-selected
    warehouse is treated as a required candidate and fails closed when it is
    inactive or short on stock.
    """
    needs: dict[tuple[str, str], int] = {}
    for item in items:
        product_id = str(item.get("product_id") or "")
        variant_id = str(item.get("variant_id") or "")
        qty = int(item.get("qty") or 0)
        if not product_id or qty <= 0:
            continue
        key = (product_id, variant_id)
        needs[key] = needs.get(key, 0) + qty
    if not needs:
        return ""

    warehouses = await _warehouse_candidates(
        db, tenant_id, destination_region.strip().upper())
    if required_warehouse_id:
        warehouses = [row for row in warehouses
                      if row.id == required_warehouse_id]

    # A newly onboarded merchant can still have Catalog stock that has not yet
    # been allocated to an ERP warehouse.  Treat that stock as available for
    # the first selected warehouse only when *no* ERP row exists for the SKU;
    # once any warehouse owns the SKU, missing rows in other warehouses mean
    # zero rather than an invitation to duplicate the Catalog master balance.
    unallocated: dict[tuple[str, str], int] = {}
    for (product_id, variant_id), _qty in needs.items():
        any_inventory = await db.scalar(select(ErpInventory.id).where(
            ErpInventory.tenant_id == tenant_id,
            ErpInventory.product_id == product_id,
            ErpInventory.variant_id == variant_id).limit(1))
        if any_inventory:
            continue
        if variant_id:
            variants = await catalog_client.variants(
                tenant_id=tenant_id, product_ids=[product_id],
                include_inactive=True, db=db)
            snapshot = next((row for row in variants
                             if str(row.get("id") or "") == variant_id), None)
        else:
            snapshot = await catalog_client.product(
                tenant_id=tenant_id, product_id=product_id, db=db)
        if snapshot is not None:
            unallocated[(product_id, variant_id)] = (
                int(snapshot.get("stock", 0))
                + int(snapshot.get("reserved_stock", 0)))

    chosen = ""
    for warehouse in warehouses:
        available = True
        for (product_id, variant_id), qty in needs.items():
            if await _available_in_warehouse(
                    db, tenant_id, warehouse.id, product_id, variant_id, qty):
                continue
            if unallocated.get((product_id, variant_id), -1) >= qty:
                continue
            available = False
            break
        if available:
            chosen = warehouse.id
            break
    if not chosen:
        return ""

    await enqueue_event(
        db, tenant_id=tenant_id, event_type="inventory.package_routed",
        idempotency_key=(idempotency_key
                         or f"package-route:{tenant_id}:{_now().timestamp()}"),
        aggregate_type="fulfillment_package", aggregate_id=chosen,
        payload={
            "tenant_id": tenant_id,
            "warehouse_id": chosen,
            "required_warehouse_id": required_warehouse_id,
            "destination_region": destination_region,
            "items": [
                {"product_id": product_id, "variant_id": variant_id,
                 "qty": qty}
                for (product_id, variant_id), qty in needs.items()
            ],
        })
    return chosen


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


def _field(value, name: str, default=""):
    if isinstance(value, Mapping):
        return value.get(name, default)
    # Compatibility with the old single-process caller: this is deliberately
    # duck-typed and does not import or couple to the ORDER ORM classes.
    return getattr(value, name, default)


def _set_field(value, name: str, new_value) -> None:
    if isinstance(value, Mapping):
        value[name] = new_value
    else:
        setattr(value, name, new_value)


async def assign_shipment_warehouses(db, *, tenant_id: str, shipment: Mapping,
                                     shipment_items: list[Mapping],
                                     destination_region: str = "") -> list[str]:
    """D2-3：把路由结果写回订单 RPC 的 shipment/item value DTO。

    商品/规格事实必须由订单服务通过 ``ErpOrderClient.shipment_detail`` 或
    ``create_shipment`` RPC 注入。ERP 不查询 ORDER ORM，也不持有订单会话；
    调用方把返回的 warehouse_id DTO 交回订单 RPC 持久化。
    """
    items: list[dict] = []
    for si in shipment_items:
        items.append({
            "product_id": _field(si, "product_id", ""),
            "variant_id": _field(si, "variant_id", ""),
            "qty": _field(si, "qty", 0),
        })
    routes = await route_order_items(
        db, tenant_id=tenant_id, items=items,
        destination_region=destination_region,
        idempotency_key=f"shipment-route:{_field(shipment, 'id', '')}")
    for si, wid in zip(shipment_items, routes):
        _set_field(si, "warehouse_id", wid)
    _set_field(shipment, "warehouse_id", routes[0] if routes else "")
    return routes
