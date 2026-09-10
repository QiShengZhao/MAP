import asyncio
import logging
from datetime import datetime, timedelta

from sqlalchemy import select, update

from map_platform.config import settings
from app.domain.models import (ApprovalRequest, ApprovalStatus, Run, RunStatus)
from agent.execution.run_statemachine import InvalidTransition, StaleTransition, transition
from map_platform import db as db_mod
from map_platform.redis_client import get_redis, redis_client
from app.infra.service_client import order_client, support_client
from agent.platform_services.notifications import send_webhook
from agent.scheduling import registry
# import 本行触发各泳道 job 模块的顶层注册副作用（parallel-plan §3-4）；
# 此后新增定时任务只需要在 job_modules.py 里加一行 import，不再编辑本文件。
from agent.scheduling import job_modules  # noqa: F401
from agent.scheduling.queue import RunQueue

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

async def scan_support_sla_breaches() -> int:
    """扫描首响超时的工单：未回复且已过 sla_due_at → sla_breached。

    只标记，不自动关单；告警靠邮件通知运营，避免误伤还在跟进的单。
    """
    now = datetime.utcnow()
    if support_client.remote:
        marked = await support_client.scan_sla_breaches(now=now.isoformat())
    else:
        # Explicit compatibility mode for the monolith/test harness only.
        # Production with a missing SUPPORT_SERVICE_URL fails closed in the
        # client and never opens the platform session here.
        async with db_mod.session_factory() as db:
            marked = await support_client.scan_sla_breaches(
                now=now.isoformat(), db=db)
    if marked:
        log.warning("marked %d support tickets as SLA breached", marked)
    return marked


async def run_shop_ops_automations() -> int:
    """定时触发商城运营自动化（低库存巡检 + 汇率登记）。

    用 Redis 节流：低库存每 30 分钟、汇率每 6 小时最多跑一次，避免刷屏。
    """
    r = await get_redis()
    kinds = []
    if await r.set("ops:throttle:low_stock", "1", nx=True, ex=1800):
        kinds.append("low_stock")
    if await r.set("ops:throttle:fx", "1", nx=True, ex=21600):
        kinds.append("fx")
    if not kinds:
        return 0
    from app.infra.commerce_admin_client import catalog_admin_client
    from app.infra.service_client import platform_client
    ptid = await platform_client.platform_tenant_id(None)
    result = await catalog_admin_client.request_json(
        "POST", "/internal/platform-admin/automation/run",
        json={"tenant_id": ptid, "kinds": kinds})
    log.info("shop ops automation finished kinds=%s actions=%s",
             kinds, result.get("actions", 0))
    return int(result.get("runs", 0))

async def cancel_unpaid_shop_orders() -> int:
    """超时未支付的商城订单自动取消并回补库存。

    资损防护：Stripe 会话有效期（~24h）长于订单超时（30min），
    取消前先查会话真实状态；已支付则确认收款，查询失败则下轮重试。
    """
    cutoff = datetime.utcnow() - timedelta(minutes=SHOP_PAYMENT_TIMEOUT_MINUTES)
    if order_client.remote:
        result = await order_client.cancel_unpaid(cutoff=cutoff.isoformat())
    else:
        async with db_mod.session_factory() as db:
            result = await order_client.cancel_unpaid(
                cutoff=cutoff.isoformat(), db=db)
    cancelled = int(result.get("cancelled", 0))
    confirmed = int(result.get("confirmed", 0))
    if cancelled or confirmed:
        log.info("cancelled %d unpaid shop orders (pre-check confirmed %d)",
                 cancelled, confirmed)
    return cancelled




async def shop_tracking_loop():
    interval = max(settings.TRACK17_POLL_MINUTES, 5) * 60
    while True:
        try:
            await order_client.poll_tracking()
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


# ==================== 注册器接线（W0 一次性改造，parallel-plan §3-4）====
#
# 下面这批 register() 调用是把改造前 main() 里硬编码的两串 job（tick 阶段
# 顺序调用 + 后台常驻 create_task）原样搬进注册器——函数本体一个字没动，
# 顺序、异常处理边界（tick 阶段共享一个 try/except）、各自的 sleep 间隔全部
# 不变。此后任何新 job（本任务的 guard_metrics_timer 是第一个）走
# job_modules.py 那条路子注册，不再在这里加代码。


async def _beat_scheduler() -> None:
    from agent.platform_services.pipeline_health import beat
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
