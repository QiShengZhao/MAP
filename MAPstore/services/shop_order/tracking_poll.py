"""Order-owned carrier tracking poller."""
import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from MAPstore.core.config import settings
from MAPstore.core import database as db_mod
from MAPstore.core.db_bindings import ORDER
from MAPstore.backend.domain.commerce_order_models import (
    Order, Shipment, TrackingEvent, tracking_event_fingerprint)
from MAPstore.backend.platform_services.carriers import (
    RegistrationResult, get_carrier_adapter, normalize_carrier_status)
from MAPstore.contracts.order import ALLOWED as ORDER_ALLOWED, DELIVERED
from MAPstore.services.shop_order import order_statemachine as osm

import logging
log = logging.getLogger("shop_order.tracking")
_TRACKING_TERMINAL_STATUSES = {"delivered", "exception", "returned"}
_TRACKING_PROGRESS_STATUSES = {"shipped", "in_transit", "out_for_delivery"}
_TRACKING_STATUS_PRIORITY = {
    "shipped": 1, "in_transit": 2, "out_for_delivery": 3, "delivered": 4,
}

def _parse_iso(ts):
    if isinstance(ts, datetime):
        return (ts.astimezone(timezone.utc).replace(tzinfo=None)
                if ts.tzinfo else ts)
    if not isinstance(ts, str):
        return None
    try:
        d = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return (d.astimezone(timezone.utc).replace(tzinfo=None)
                if d.tzinfo else d)
    except Exception:
        return None


@dataclass(frozen=True)
class _ShipmentSnapshot:
    id: str
    tenant_id: str
    order_id: str
    carrier: str
    tracking_no: str
    track17_num: str
    track17_registered: bool


def _tracking_event_key(occurred_at, location: str, description: str) -> tuple:
    """返回轮询内/库内去重键；并发轮询仍需数据库唯一约束才能完全防重。"""
    return occurred_at, str(location or "").strip(), str(description or "").strip()


def _apply_tracking_status(shipment: Shipment, order: Order | None,
                           raw_status, *,
                           siblings: Sequence[Shipment] = ()) -> str:
    """单向应用承运商状态；异常只影响运单，不关闭订单。

    ``siblings`` 是同一订单的**其他**运单。默认空序列＝一单一运单，行为与
    B2-1 之前完全一致，既有那批不带 DB 的调用因此不受影响。
    """
    status = normalize_carrier_status(raw_status)
    current = normalize_carrier_status(shipment.status)
    if current == "delivered":
        return current
    if current in (_TRACKING_TERMINAL_STATUSES - {"delivered"}):
        return current
    if (current in _TRACKING_STATUS_PRIORITY
            and status in _TRACKING_STATUS_PRIORITY
            and _TRACKING_STATUS_PRIORITY[status]
            <= _TRACKING_STATUS_PRIORITY[current]):
        return current
    if status == "delivered":
        shipment.status = "delivered"
        shipment.delivered_at = shipment.delivered_at or datetime.utcnow()
        # 这是唯一**不**走 osm.transition 的订单状态写入，原因是本函数按设计
        # 是同步纯函数：它只对内存里的 ORM 对象做判定，不持有会话（17 处测试
        # 都不带 DB 调它）。硬塞 CAS 需要注入会话并重写这批测试，超出 B1-2 的
        # 范围。折中是**判定条件走状态机**，避免这里出现一份与状态机分叉的
        # 硬编码规则；实际写入仍由调用方所在事务提交。
        # 遗留风险：此处无 CAS，与并发退款同时发生时可能覆盖。B2 重做履约/
        # 轨迹时连同 Shipment 一并收敛。
        #
        # 多运单（B2-1 起可能出现）：**所有包裹都妥投才算订单妥投**。只看当前
        # 这一条的话，第一个包裹签收就会把整单标成已完成——那会提前启动售后
        # 窗口、提前触发结算，而剩下的货可能还在路上甚至还没出库。
        #
        # 另一个维度由状态机兜住而不在这里判：订单若只发了一部分
        # （partially_shipped），ALLOWED 表里没有 partially_shipped ->
        # delivered 这条边，can_transition 直接为假。发货进度与轨迹进度是两回
        # 事，各自守在合适的层，不要在这里再抄一份行级判断。
        others_delivered = all(
            normalize_carrier_status(s.status) == "delivered"
            for s in siblings)
        if (order and others_delivered
                and DELIVERED in ORDER_ALLOWED.get(order.status, ())):
            order.status = DELIVERED
    elif status == "returned":
        shipment.status = "returned"
    elif status == "exception":
        shipment.status = "exception"
    elif status in _TRACKING_PROGRESS_STATUSES:
        shipment.status = status
    return status


async def _append_tracking_events(db, shipment: Shipment,
                                  events: list[dict]) -> bool:
    """按规范化时间和描述增量写入事件，返回是否新增事件。"""
    seen = {_tracking_event_key(e.occurred_at, e.location, e.description)
            for e in (await db.scalars(select(TrackingEvent).where(
                TrackingEvent.shipment_id == shipment.id))).all()}
    added = False
    for event in events or []:
        try:
            if not isinstance(event, dict):
                continue
            occurred = _parse_iso(event.get("occurred_at"))
            location = str(event.get("location") or "").strip()
            description = str(event.get("description") or "").strip()
            key = _tracking_event_key(occurred, location, description)
            if key in seen:
                continue
            seen.add(key)
        except (TypeError, ValueError, AttributeError):
            continue
        try:
            async with db.begin_nested():
                db.add(TrackingEvent(
                    tenant_id=shipment.tenant_id,
                    shipment_id=shipment.id,
                    occurred_at=occurred,
                    location=location,
                    description=description,
                    event_fingerprint=tracking_event_fingerprint(
                        occurred, location, description)))
                await db.flush()
            added = True
        except IntegrityError:
            # 并发轮询可能已写入同一指纹；保存点回滚后继续其他事件。
            continue
    return added


async def poll_shop_tracking() -> int:
    """按承运商轮询轨迹，增量入库；终态同步订单。返回更新运单数。"""
    # 只在这里读取快照，退出会话后再进行外部网络调用。
    async with db_mod.session_for(ORDER) as db:
        shipments = (await db.scalars(select(Shipment).where(
            Shipment.status.in_(["shipped", "in_transit",
                                 "out_for_delivery"])))).all()
        snapshots = [
            _ShipmentSnapshot(
                id=s.id, tenant_id=s.tenant_id, order_id=s.order_id,
                carrier=s.carrier, tracking_no=s.tracking_no,
                track17_num=s.track17_num,
                track17_registered=s.track17_registered)
            for s in shipments]

    adapters = {}
    grouped: dict[object, list[_ShipmentSnapshot]] = {}
    for snapshot in snapshots:
        if snapshot.carrier not in adapters:
            adapters[snapshot.carrier] = get_carrier_adapter(snapshot.carrier)
        adapter = adapters[snapshot.carrier]
        if adapter is None or not adapter.enabled:
            continue
        grouped.setdefault(adapter, []).append(snapshot)

    work: list[tuple[_ShipmentSnapshot, RegistrationResult, str, object]] = []
    for adapter, carrier_shipments in grouped.items():
        registrations: dict[str, RegistrationResult] = {}
        for snapshot in carrier_shipments:
            result = RegistrationResult(
                registered=snapshot.track17_registered,
                tracking_number=snapshot.track17_num or None)
            if not snapshot.track17_registered and snapshot.tracking_no:
                try:
                    result = await adapter.register(snapshot.tracking_no)
                except Exception:
                    log.exception("carrier registration failed: %s",
                                  snapshot.tracking_no)
            registrations[snapshot.id] = result

        numbers = []
        for snapshot in carrier_shipments:
            result = registrations[snapshot.id]
            number = (result.tracking_number or snapshot.track17_num or
                      snapshot.tracking_no)
            if number:
                numbers.append(number)
        info: dict = {}
        limit = max(int(getattr(adapter, "BATCH_LIMIT", 40)), 1)
        for i in range(0, len(numbers), limit):
            batch = numbers[i:i + limit]
            try:
                info.update(await adapter.get_track_info(batch))
            except Exception:
                log.exception("carrier tracking batch failed: %s", batch)
        for snapshot in carrier_shipments:
            result = registrations[snapshot.id]
            number = (result.tracking_number or snapshot.track17_num or
                      snapshot.tracking_no)
            work.append((snapshot, result, number, info.get(number)))

    if not work:
        return 0

    updated = 0
    changed = False
    async with db_mod.session_for(ORDER) as db:
        shipment_rows = (await db.scalars(
            select(Shipment).where(
                Shipment.id.in_([item[0].id for item in work]))
            .with_for_update())).all()
        rows = {s.id: s for s in shipment_rows}
        order_ids = {s.order_id for s in shipment_rows}
        order_rows = (await db.scalars(
            select(Order).where(Order.id.in_(order_ids))
            .with_for_update())).all()
        orders = {o.id: o for o in order_rows}
        # 兄弟运单必须在**拿到订单行锁之后**再读。两个轮询进程各自处理同一
        # 订单的不同包裹时，各自只锁住自己那条 shipment（互不相干），真正把
        # 它们串起来的是上面这把订单锁；先读兄弟就会两边都看到「还有包裹没
        # 到」，于是谁都不敢标妥投，订单永远停在 shipped。
        sibling_rows = (await db.scalars(select(Shipment).where(
            Shipment.order_id.in_(order_ids)))).all()
        siblings_by_order: dict[str, list[Shipment]] = {}
        for row in sibling_rows:
            siblings_by_order.setdefault(row.order_id, []).append(row)
        for snapshot, registration, number, data in work:
            shipment = rows.get(snapshot.id)
            if shipment is None:
                continue
            if registration.registered:
                if registration.tracking_number:
                    shipment.track17_num = registration.tracking_number
                if not shipment.track17_registered:
                    shipment.track17_registered = True
                    changed = True
            if not data:
                continue
            updated += 1
            if hasattr(data, "status"):
                status, events = getattr(data, "status", ""), getattr(
                    data, "events", [])
            else:
                status = data.get("status", "") if isinstance(data, dict) else ""
                events = data.get("events", []) if isinstance(data, dict) else []
            order = orders.get(shipment.order_id)
            siblings = [s for s in siblings_by_order.get(shipment.order_id, [])
                        if s.id != shipment.id]
            original_order_status = order.status if order is not None else ""
            _apply_tracking_status(shipment, order, status, siblings=siblings)
            if (order is not None and order.status == DELIVERED
                    and original_order_status != DELIVERED):
                # The pure helper keeps its historical in-memory contract for
                # adapter tests, while persistence must use the order CAS state
                # machine. Otherwise a simultaneous refund can be overwritten
                # by a late carrier poll after the row lock snapshot.
                order.status = original_order_status
                try:
                    await osm.transition(
                        db, order, DELIVERED,
                        reason=f"carrier delivered shipment {shipment.id}")
                except (osm.InvalidOrderTransition,
                        osm.StaleOrderTransition):
                    log.warning(
                        "delivery transition rejected after concurrent order change: %s",
                        order.order_no)
            if shipment.status == "shipped" and events:
                shipment.status = "in_transit"
            changed = (await _append_tracking_events(db, shipment, events)
                       or changed)
        if updated or changed:
            await db.commit()
            log.info("track17 poll updated %d shipments", updated)
    return updated


async def tracking_poll_loop() -> None:
    """Continuously refresh active buyer shipments inside their owner service.

    Keeping this loop in Order lets the independently deployed commerce stack
    update tracking without requiring the platform/Agent scheduler process.
    """
    configured_interval = getattr(
        settings, "LOGISTICS_POLL_MINUTES",
        getattr(settings, "TRACK17_POLL_MINUTES", 30))
    interval = max(int(configured_interval), 5) * 60
    while True:
        try:
            await poll_shop_tracking()
        except Exception:  # noqa: BLE001
            log.exception("shop tracking poll error")
        await asyncio.sleep(interval)
