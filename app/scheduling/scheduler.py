import asyncio
import logging
from datetime import datetime, timedelta

from sqlalchemy import select, update

from app.config import settings
from app.domain.models import (ApprovalRequest, ApprovalStatus, Order,
                               OrderItem, Product, Run, RunStatus, Shipment,
                               TrackingEvent)
from app.execution.run_statemachine import InvalidTransition, StaleTransition, transition
from app.infra import db as db_mod
from app.infra.redis_client import get_redis, redis_client
from app.platform_services.carriers import get_carrier_adapter
from app.platform_services.notifications import send_webhook
from app.scheduling.queue import RunQueue

log = logging.getLogger("scheduler")
STUCK_RUN_MINUTES, APPROVAL_EXPIRE_HOURS = 30, 24
SHOP_PAYMENT_TIMEOUT_MINUTES = 30  # 商城订单未支付超时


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

async def cancel_unpaid_shop_orders() -> int:
    """超时未支付的商城订单自动取消并回补库存。

    资损防护：Stripe 会话有效期（~24h）长于订单超时（30min），
    取消前先查会话真实状态；已支付则确认收款，查询失败则下轮重试。
    """
    from app.api.routes_shop import _restock_order, confirm_shop_order
    cutoff = datetime.utcnow() - timedelta(minutes=SHOP_PAYMENT_TIMEOUT_MINUTES)
    cancelled = 0
    confirmed = 0
    async with db_mod.session_factory() as db:
        rows = (await db.scalars(select(Order).where(
            Order.status == "pending_payment",
            Order.created_at < cutoff))).all()
        for order in rows:
            if order.stripe_session_id:
                from app.platform_services.stripe_shop import (
                    StripeShopClient, StripeShopError)
                try:
                    session = await StripeShopClient().get_session(
                        order.stripe_session_id)
                except StripeShopError:
                    log.warning("stripe pre-check failed, retry next tick: %s",
                                order.order_no)
                    continue
                if session.get("payment_status") == "paid":
                    await confirm_shop_order(
                        db, order.order_no,
                        session.get("payment_intent") or "")
                    confirmed += 1
                    continue
            order.status = "cancelled"
            await _restock_order(db, order)
            cancelled += 1
        if cancelled or confirmed:
            await db.commit()
            log.info("cancelled %d unpaid shop orders (pre-check confirmed %d)",
                     cancelled, confirmed)
    return cancelled


def _parse_iso(ts: str):
    try:
        d = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return d.replace(tzinfo=None) if d.tzinfo else d
    except Exception:
        return None


async def poll_shop_tracking() -> int:
    """按承运商轮询轨迹，增量入库；终态同步订单。返回更新运单数。"""
    updated = 0
    changed = False
    async with db_mod.session_factory() as db:
        shipments = (await db.scalars(select(Shipment).where(
            Shipment.status.in_(["shipped", "in_transit"])))).all()
        adapters = {}
        grouped: dict[object, list[Shipment]] = {}
        for s in shipments:
            adapter = adapters.setdefault(s.carrier,
                                          get_carrier_adapter(s.carrier))
            if adapter is None or not adapter.enabled:
                continue
            grouped.setdefault(adapter, []).append(s)

        for adapter, carrier_shipments in grouped.items():
            # 未注册的先补注册（发货时注册失败的重试）。
            for s in carrier_shipments:
                if s.track17_registered or not s.tracking_no:
                    continue
                try:
                    result = await adapter.register(s.tracking_no)
                except Exception:
                    log.exception("carrier registration failed: %s",
                                  s.tracking_no)
                    continue
                if result:
                    s.track17_num = result
                    s.track17_registered = True
                    changed = True
                elif (getattr(adapter, "last_register_result", None) or
                      {}).get("registered"):
                    s.track17_registered = True
                    changed = True

            numbers = [s.track17_num or s.tracking_no
                       for s in carrier_shipments if s.tracking_no]
            info: dict = {}
            limit = max(int(getattr(adapter, "BATCH_LIMIT", 40)), 1)
            for i in range(0, len(numbers), limit):
                batch = numbers[i:i + limit]
                try:
                    info.update(await adapter.get_track_info(batch))
                except Exception:
                    log.exception("carrier tracking batch failed: %s", batch)
                    continue

            for s in carrier_shipments:
                query_number = s.track17_num or s.tracking_no
                data = info.get(query_number)
                if not data:
                    continue
                if hasattr(data, "status"):
                    status, events = data.status, data.events
                else:
                    status, events = data.get("status", ""), data.get("events")
                updated += 1
                if s.status == "shipped" and events:
                    s.status = "in_transit"
                if status == "delivered":
                    s.status = "delivered"
                    s.delivered_at = s.delivered_at or datetime.utcnow()
                    order = await db.get(Order, s.order_id)
                    if order and order.status == "shipped":
                        order.status = "delivered"
                elif status == "exception":
                    s.status = "exception"
                # 增量去重：同 (occurred_at, description) 不重复入库（统一解析后比较）
                seen = {(e.occurred_at, e.description) for e in (await db.scalars(
                    select(TrackingEvent).where(
                        TrackingEvent.shipment_id == s.id))).all()}
                for ev in events or []:
                    occurred = _parse_iso(ev.get("occurred_at") or "")
                    key = (occurred, ev.get("description") or "")
                    if key in seen:
                        continue
                    seen.add(key)
                    db.add(TrackingEvent(tenant_id=s.tenant_id, shipment_id=s.id,
                                         occurred_at=occurred,
                                         location=ev.get("location") or "",
                                         description=ev.get("description") or ""))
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


async def main():
    logging.basicConfig(level=logging.INFO)
    await RunQueue.ensure_group()
    asyncio.create_task(resume_scanner_loop())
    asyncio.create_task(stale_paused_scanner_loop())
    asyncio.create_task(shop_tracking_loop())
    while True:
        try:
            await recover_stuck_runs()
            await expire_stale_approvals()
            await cancel_unpaid_shop_orders()
            recovered = await recover_unqueued_runs()
            if recovered:
                log.warning("re-dispatched %d queued runs", recovered)
        except Exception:
            log.exception("scheduler tick failed")
        await asyncio.sleep(60)


if __name__ == "__main__":
    asyncio.run(main())
