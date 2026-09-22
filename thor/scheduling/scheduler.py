import asyncio
import logging
from datetime import datetime, timedelta

from sqlalchemy import select, update

from thor_platform.config import settings
from thor.domain.models import (ApprovalRequest, ApprovalStatus,
                                ExecutionDispatchOutbox, ExecutionInvocation,
                                Run, RunStatus, Session)
from thor.execution.dispatch_outbox import (
    ExecutionDispatchOutboxRelay,
    ExecutionDispatchOutboxService,
)
from thor.execution.run_statemachine import InvalidTransition, StaleTransition, transition
from thor_platform import db as db_mod
from thor_platform.redis_client import get_redis, redis_client
from thor.platform_services.notifications import send_webhook
from thor.scheduling import registry
# import 本行触发各泳道 job 模块的顶层注册副作用（parallel-plan §3-4）；
# 此后新增定时任务只需要在 job_modules.py 里加一行 import，不再编辑本文件。
from thor.scheduling import job_modules  # noqa: F401
from thor.scheduling.queue import RunQueue

log = logging.getLogger("scheduler")
STUCK_RUN_MINUTES, APPROVAL_EXPIRE_HOURS = 30, 24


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
    """Compatibility repair for legacy queued Runs without an outbox intent."""
    owns_session = db is None
    if owns_session:
        ctx = db_mod.session_factory()
        db = await ctx.__aenter__()
    try:
        failed = await ExecutionDispatchOutboxService.fail_dead_run_deliveries(db)
        if failed and owns_session:
            await db.commit()
        has_outbox = select(ExecutionDispatchOutbox.id).where(
            ExecutionDispatchOutbox.tenant_id == Run.tenant_id,
            ExecutionDispatchOutbox.execution_kind == "run",
            ExecutionDispatchOutbox.execution_id == Run.id,
        ).exists()
        rows = (await db.scalars(
            select(Run).where(
                Run.status == RunStatus.queued,
                ~has_outbox,
            )
            .order_by(Run.created_at).limit(100))).all()
        recovered = 0
        for run in rows:
            session = await db.scalar(select(Session).where(
                Session.id == run.session_id,
                Session.tenant_id == run.tenant_id,
            ))
            if (
                session is None
                or not str(session.workspace_id or "").strip()
                or not str(run.application_id or "").strip()
                or session.application_id != run.application_id
                or int(run.dispatch_generation or 0) != 0
            ):
                log.warning(
                    "legacy queued run identity invalid; run_id=%s",
                    run.id)
                continue
            marker = RunQueue.dispatch_key(
                str(run.id), 0, kind="run", resume=False,
                manual_resume=False)
            if await redis_client.exists(marker):
                continue
            if await RunQueue.enqueue(
                    str(run.tenant_id), str(run.id),
                    workspace_id=str(session.workspace_id), kind="run",
                    application_id=str(run.application_id), resume=False,
                    manual_resume=False, dispatch_generation=0):
                recovered += 1
        return recovered
    finally:
        if owns_session:
            await ctx.__aexit__(None, None, None)


async def _requeue_paused_run(run: Run) -> None:
    run_id = str(run.id or "")
    tenant_id = str(run.tenant_id or "")
    if not run_id or not tenant_id:
        raise ValueError("paused run identity is incomplete")
    async with db_mod.session_factory() as db:
        stored = await db.scalar(select(Run).where(
            Run.id == run_id,
            Run.tenant_id == tenant_id,
        ))
        if stored is None:
            raise ValueError("paused run identity is invalid")
        session = await db.scalar(select(Session).where(
            Session.id == stored.session_id,
            Session.tenant_id == tenant_id,
        ))
        if (
            session is None
            or not str(session.workspace_id or "").strip()
            or not str(stored.application_id or "").strip()
            or session.application_id != stored.application_id
            or int(stored.dispatch_generation or 0) != 0
        ):
            raise ValueError("paused run session identity is invalid")
        if not str(stored.invocation_id or "").strip():
            raise ValueError("paused run invocation identity is invalid")
        invocation = await db.scalar(select(ExecutionInvocation).where(
            ExecutionInvocation.id == stored.invocation_id,
            ExecutionInvocation.tenant_id == tenant_id,
            ExecutionInvocation.execution_kind == "run",
            ExecutionInvocation.execution_id == run_id,
        ))
        if invocation is None:
            raise ValueError("paused run invocation identity is invalid")
        try:
            await transition(
                db, run_id, "paused", "queued", reason="auto-resume",
                commit=False)
        except (StaleTransition, InvalidTransition):
            return
        await db.refresh(stored)
        workspace_id = str(session.workspace_id)
        application_id = str(stored.application_id)
        await ExecutionDispatchOutboxService.enqueue_run(
            db,
            run=stored,
            invocation=invocation,
            tenant_id=tenant_id,
            application_id=application_id,
            workspace_id=workspace_id,
            resume=True,
            manual_resume=True,
            dispatch_generation=0,
        )
        await db.commit()
    try:
        await ExecutionDispatchOutboxRelay.dispatch_due(
            limit=1, execution_id=run_id)
    except Exception:
        log.warning(
            "manual resume relay unavailable; run_id=%s", run_id)
    log.info("run %s requeued for resume", run_id)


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
    from thor.platform_services.pipeline_health import beat
    await beat("scheduler")


async def _recover_unqueued_and_log() -> None:
    recovered = await recover_unqueued_runs()
    if recovered:
        log.warning("re-dispatched %d queued runs", recovered)


registry.register(registry.Job("recover_stuck_runs", recover_stuck_runs, kind="tick"))
registry.register(registry.Job("expire_stale_approvals", expire_stale_approvals, kind="tick"))
registry.register(registry.Job("beat_scheduler", _beat_scheduler, kind="tick"))
registry.register(registry.Job("recover_unqueued_runs", _recover_unqueued_and_log, kind="tick"))

registry.register(registry.Job("resume_scanner_loop", resume_scanner_loop, kind="background"))
registry.register(registry.Job("stale_paused_scanner_loop", stale_paused_scanner_loop, kind="background"))

# Commerce jobs are registered conditionally — only when X-application clients
# are available (monolith/backend). The standalone agent skips them; X apps
# connect via the control plane instead.
try:
    from thor.scheduling.commerce_jobs import register_commerce_jobs
    register_commerce_jobs(registry)
except ImportError:
    pass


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
