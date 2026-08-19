import asyncio
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.config import settings
from app.domain.models import (ApprovalRequest, ApprovalStatus, Order,
                               OrderItem, Product, Run, RunStatus, Shipment,
                               SupportTicket, TrackingEvent)
from app.domain.models import tracking_event_fingerprint
from agent.execution.run_statemachine import InvalidTransition, StaleTransition, transition
from app.infra import db as db_mod
from app.infra.redis_client import get_redis, redis_client
from MAPstore.backend.platform_services.carriers import (
    RegistrationResult, get_carrier_adapter, normalize_carrier_status)
from app.platform_services.notifications import send_webhook
from app.scheduling import registry
# import 本行触发各泳道 job 模块的顶层注册副作用（parallel-plan §3-4）；
# 此后新增定时任务只需要在 job_modules.py 里加一行 import，不再编辑本文件。
from app.scheduling import job_modules  # noqa: F401
from app.scheduling.queue import RunQueue

log = logging.getLogger("scheduler")
STUCK_RUN_MINUTES, APPROVAL_EXPIRE_HOURS = 30, 24
SHOP_PAYMENT_TIMEOUT_MINUTES = 30  # 商城订单未支付超时
_TRACKING_TERMINAL_STATUSES = {"delivered", "exception", "returned"}
_TRACKING_PROGRESS_STATUSES = {"shipped", "in_transit", "out_for_delivery"}
_TRACKING_STATUS_PRIORITY = {
    "shipped": 1,
    "in_transit": 2,
    "out_for_delivery": 3,
    "delivered": 4,
}


async def recover_stuck_runs():
    async with db_mod.session_factory() as db:
        cutoff = datetime.utcnow() - timedelta(minutes=STUCK_RUN_MINUTES)
        rows = (await db.execute(select(Run).where(
            Run.status == RunStatus.running,
            Run.started_at < cutoff))).scalars().all()
        for run in rows:
            if await redis_client.exists(f"lock:run:{run.id}"):
                continue
            run.status, run.error = RunStatus.failed, "worker lost (recovered)"
            log.warning("recovered stuck run %s", run.id)
        await db.commit()


async def expire_stale_approvals():
    async with db_mod.session_factory() as db:
        cutoff = datetime.utcnow() - timedelta(hours=APPROVAL_EXPIRE_HOURS)
        await db.execute(update(ApprovalRequest)
            .where(ApprovalRequest.status == ApprovalStatus.pending,
                   ApprovalRequest.created_at < cutoff)
            .values(status=ApprovalStatus.expired))
        await db.commit()


async def recover_unqueued_runs(db=None) -> int:
    """Re-dispatch queued runs that have no atomic Redis dispatch marker."""
    owns_session = db is None
    if owns_session:
        ctx = db_mod.session_factory()
        db = await ctx.__aenter__()
    try:
        rows = (await db.scalars(
            select(Run).where(Run.status == RunStatus.queued)
            .order_by(Run.created_at).limit(100))).all()
        recovered = 0
        for run in rows:
            if await redis_client.exists(RunQueue.dispatch_key(str(run.id))):
                continue
            if await RunQueue.enqueue(str(run.tenant_id), str(run.id)):
                recovered += 1
        return recovered
    finally:
        if owns_session:
            await ctx.__aexit__(None, None, None)


async def _requeue_paused_run(run: Run) -> None:
    async with db_mod.session_factory() as db:
        try:
            await transition(db, str(run.id), "paused", "queued", reason="auto-resume")
        except (StaleTransition, InvalidTransition):
            return
    await RunQueue.enqueue(str(run.tenant_id), str(run.id), resume=True)
    log.info("run %s requeued for resume", run.id)


async def cancel_stale_paused_runs() -> int:
    """Paused 超过 PAUSED_RUN_MAX_DAYS 的 Run 自动 cancel 并通知。"""
    days = settings.PAUSED_RUN_MAX_DAYS
    if days <= 0:
        return 0
    cutoff = datetime.utcnow() - timedelta(days=days)
    cancelled = 0
    async with db_mod.session_factory() as db:
        rows = (await db.scalars(
            select(Run).where(
                Run.status == RunStatus.paused,
                Run.paused_at.is_not(None),
                Run.paused_at < cutoff,
            ).limit(100))).all()
        for run in rows:
            try:
                await transition(db, str(run.id), "paused", "cancelled",
                                 reason=f"auto-cancel: paused>{days}d", commit=False)
            except (StaleTransition, InvalidTransition):
                continue
            run.finished_at = datetime.utcnow()
            run.error = f"paused run auto-cancelled after {days} days"
            cancelled += 1
            await send_webhook({
                "event": "run.paused_stale_cancelled",
                "tenant_id": str(run.tenant_id),
                "run_id": str(run.id),
                "paused_at": run.paused_at.isoformat() if run.paused_at else None,
                "max_days": days,
            })
        if cancelled:
            await db.commit()
            log.info("auto-cancelled %d stale paused runs", cancelled)
    return cancelled


async def stale_paused_scanner_loop():
    while True:
        try:
            await cancel_stale_paused_runs()
        except Exception:
            log.exception("stale paused scanner error")
        await asyncio.sleep(3600)


# ==================== 跨境商城 ====================

async def scan_support_sla_breaches() -> int:
    """扫描首响超时的工单：未回复且已过 sla_due_at → sla_breached。

    只标记，不自动关单；告警靠邮件通知运营，避免误伤还在跟进的单。
    """
    from MAPstore.services.shop_support import support_flow as flow
    from MAPstore.backend.platform_services import shop_mail

    now = datetime.utcnow()
    marked = 0
    async with db_mod.session_factory() as db:
        rows = (await db.scalars(select(SupportTicket).where(
            SupportTicket.status.in_(list(flow.ACTIVE_STATUSES)),
            SupportTicket.first_reply_at.is_(None),
            SupportTicket.sla_due_at.is_not(None),
            SupportTicket.sla_due_at < now,
            SupportTicket.sla_breached.is_(False),
        ).limit(200))).all()
        for ticket in rows:
            ticket.sla_breached = True
            ticket.updated_at = now
            marked += 1
            try:
                await shop_mail._send_admin(
                    f"[MAP Shop] SLA 超时：{ticket.subject}",
                    f"工单 {ticket.id} 已超过首响时限（{ticket.sla_due_at}），"
                    f"优先级 {ticket.priority}，时区 {ticket.timezone}。")
            except Exception:
                log.exception("sla breach mail failed for %s", ticket.id)
        if marked:
            await db.commit()
            log.warning("marked %d support tickets as SLA breached", marked)
    return marked


async def run_shop_ops_automations() -> int:
    """定时触发商城运营自动化（低库存巡检 + 汇率登记）。

    用 Redis 节流：低库存每 30 分钟、汇率每 6 小时最多跑一次，避免刷屏。
    """
    from MAPstore.backend.platform_services import shop_automation as auto
    from MAPstore.services.shop_common import platform_tenant_id

    r = await get_redis()
    kinds = []
    if await r.set("ops:throttle:low_stock", "1", nx=True, ex=1800):
        kinds.append(auto.KIND_LOW_STOCK)
    if await r.set("ops:throttle:fx", "1", nx=True, ex=21600):
        kinds.append(auto.KIND_FX)
    if not kinds:
        return 0
    async with db_mod.session_factory() as db:
        ptid = await platform_tenant_id(db)
        runs = await auto.run_kinds(db, ptid, kinds)
        log.info("shop ops automation finished kinds=%s actions=%s",
                 kinds, sum(len(x.actions or []) for x in runs))
        return len(runs)

async def cancel_unpaid_shop_orders() -> int:
    """超时未支付的商城订单自动取消并回补库存。

    资损防护：Stripe 会话有效期（~24h）长于订单超时（30min），
    取消前先查会话真实状态；已支付则确认收款，查询失败则下轮重试。
    """
    from MAPstore.services.shop_order import order_statemachine as osm
    from MAPstore.services.shop_order.api import _restock_order, confirm_shop_order
    cutoff = datetime.utcnow() - timedelta(minutes=SHOP_PAYMENT_TIMEOUT_MINUTES)
    cancelled = 0
    confirmed = 0
    async with db_mod.session_factory() as db:
        rows = (await db.scalars(select(Order).where(
            Order.status == "pending_payment",
            Order.created_at < cutoff))).all()
        for order in rows:
            if order.stripe_session_id:
                from MAPstore.backend.platform_services.payment import (
                    PaymentError, get_payment_provider)
                try:
                    acquirer = await get_payment_provider(
                        db, order.payment_provider or "stripe")
                    session = await acquirer.retrieve(order.stripe_session_id)
                except PaymentError:
                    log.warning("stripe pre-check failed, retry next tick: %s",
                                order.order_no)
                    continue
                if session.get("payment_status") == "paid":
                    await confirm_shop_order(
                        db, order.order_no,
                        session.get("payment_intent") or "")
                    confirmed += 1
                    continue
            try:
                await osm.transition(db, order, osm.CANCELLED,
                                     reason="payment timeout")
            except osm.StaleOrderTransition:
                # 本轮读到的还是 pending_payment，但扫描与更新之间买家付款了。
                # 跳过而不是重试：支付确认路径会把它推到 paid，这里再取消就是
                # 把一笔已收款的订单作废并回补库存。
                log.info("timeout cancel raced, order already moved: %s",
                         order.order_no)
                continue
            await _restock_order(db, order)
            cancelled += 1
        if cancelled or confirmed:
            await db.commit()
            log.info("cancelled %d unpaid shop orders (pre-check confirmed %d)",
                     cancelled, confirmed)
    return cancelled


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
        from MAPstore.services.shop_order import order_statemachine as _osm
        others_delivered = all(
            normalize_carrier_status(s.status) == "delivered"
            for s in siblings)
        if (order and others_delivered
                and _osm.can_transition(order.status, _osm.DELIVERED)):
            order.status = _osm.DELIVERED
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
    async with db_mod.session_factory() as db:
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
    async with db_mod.session_factory() as db:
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
            _apply_tracking_status(shipment, order, status, siblings=siblings)
            if shipment.status == "shipped" and events:
                shipment.status = "in_transit"
            changed = (await _append_tracking_events(db, shipment, events)
                       or changed)
        if updated or changed:
            await db.commit()
            log.info("track17 poll updated %d shipments", updated)
    return updated


async def shop_tracking_loop():
    interval = max(settings.TRACK17_POLL_MINUTES, 5) * 60
    while True:
        try:
            await poll_shop_tracking()
        except Exception:
            log.exception("shop tracking poll error")
        await asyncio.sleep(interval)


async def trajectory_archive_loop():
    """二期批次 A · N4：定期把已完成 run 的轨迹归档成可蒸馏格式。

    不挂在 run 收尾的同步路径上——归档要读全量 RunEvent 再写 S3，放进收尾流程
    会让每个 run 的结束都多背一次对象存储的延迟与故障面。旁路扫描则最坏只是
    晚几分钟归档，而 run 本身永远不受影响（batch0-plan §4.3）。
    """
    if not settings.TRAJECTORY_ARCHIVE_ENABLED:
        log.info("trajectory archive disabled")
        return
    interval = max(settings.TRAJECTORY_ARCHIVE_MINUTES, 1) * 60
    while True:
        try:
            from app.platform_services.trajectory_archive import (
                archive_finished_runs)
            async with db_mod.session_factory() as db:
                n = await archive_finished_runs(db)
            if n:
                log.info("archived %d trajectories", n)
        except Exception:
            log.exception("trajectory archive error")
        await asyncio.sleep(interval)


async def resume_scanner_loop():
    """每 30s：paused 且租户/Run 未再被暂停 → 重新入队。"""
    while True:
        try:
            async with db_mod.session_factory() as db:
                rows = (await db.scalars(
                    select(Run).where(Run.status == RunStatus.paused)
                    .order_by(Run.paused_at).limit(100))).all()
            r = await get_redis()
            for run in rows:
                if await r.exists(f"risk:paused:{run.tenant_id}"):
                    continue
                if await r.exists(f"run:{run.id}:pause"):
                    continue
                await _requeue_paused_run(run)
        except Exception:
            log.exception("resume scanner error")
        await asyncio.sleep(30)


# ==================== 注册器接线（W0 一次性改造，parallel-plan §3-4）====
#
# 下面这批 register() 调用是把改造前 main() 里硬编码的两串 job（tick 阶段
# 顺序调用 + 后台常驻 create_task）原样搬进注册器——函数本体一个字没动，
# 顺序、异常处理边界（tick 阶段共享一个 try/except）、各自的 sleep 间隔全部
# 不变。此后任何新 job（本任务的 guard_metrics_timer 是第一个）走
# job_modules.py 那条路子注册，不再在这里加代码。


async def _beat_scheduler() -> None:
    from app.platform_services.pipeline_health import beat
    await beat("scheduler")


async def _recover_unqueued_and_log() -> None:
    recovered = await recover_unqueued_runs()
    if recovered:
        log.warning("re-dispatched %d queued runs", recovered)


registry.register(registry.Job("recover_stuck_runs", recover_stuck_runs, kind="tick"))
registry.register(registry.Job("expire_stale_approvals", expire_stale_approvals, kind="tick"))
registry.register(registry.Job("cancel_unpaid_shop_orders", cancel_unpaid_shop_orders, kind="tick"))
registry.register(registry.Job("scan_support_sla_breaches", scan_support_sla_breaches, kind="tick"))
registry.register(registry.Job("run_shop_ops_automations", run_shop_ops_automations, kind="tick"))
registry.register(registry.Job("beat_scheduler", _beat_scheduler, kind="tick"))
registry.register(registry.Job("recover_unqueued_runs", _recover_unqueued_and_log, kind="tick"))

registry.register(registry.Job("resume_scanner_loop", resume_scanner_loop, kind="background"))
registry.register(registry.Job("stale_paused_scanner_loop", stale_paused_scanner_loop, kind="background"))
registry.register(registry.Job("shop_tracking_loop", shop_tracking_loop, kind="background"))
registry.register(registry.Job("trajectory_archive_loop", trajectory_archive_loop, kind="background"))


async def main():
    logging.basicConfig(level=logging.INFO)
    await RunQueue.ensure_group()
    # 强引用持有，防止极端情况下事件循环把没人引用的 task 提前 GC 掉
    # （改造前 asyncio.create_task(...) 的返回值同样未被持有；这里是纯粹
    # 的健壮性改进，不是行为变化，见 registry.start_background_jobs 注释）。
    global _background_tasks
    _background_tasks = registry.start_background_jobs()
    while True:
        try:
            await registry.run_tick_jobs()
        except Exception:
            log.exception("scheduler tick failed")
        await asyncio.sleep(60)


if __name__ == "__main__":
    asyncio.run(main())
