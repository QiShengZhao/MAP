"""Commerce-specific scheduler jobs.

These jobs depend on X-application commerce clients (order, support, catalog).
The standalone agent does not register them; the monolith/backend imports this
module to register them alongside the platform scheduler.

When the agent is fully separated, X applications register their own jobs via
the control plane. During the transition, this module preserves backward
compatibility for the monolith deployment.
"""
import asyncio
import logging
from datetime import datetime, timedelta

from thor.core import db as db_mod
from thor.core.redis_client import get_redis

log = logging.getLogger("scheduler.commerce")

SHOP_PAYMENT_TIMEOUT_MINUTES = 30


async def scan_support_sla_breaches() -> int:
    """扫描首响超时的工单：未回复且已过 sla_due_at → sla_breached。"""
    from integration.commerce.legacy_service_client import support_client
    now = datetime.utcnow()
    if support_client.remote:
        marked = await support_client.scan_sla_breaches(now=now.isoformat())
    else:
        async with db_mod.session_factory() as db:
            marked = await support_client.scan_sla_breaches(
                now=now.isoformat(), db=db)
    if marked:
        log.warning("marked %d support tickets as SLA breached", marked)
    return marked


async def run_shop_ops_automations() -> int:
    """定时触发商城运营自动化（低库存巡检 + 汇率登记）。"""
    r = await get_redis()
    kinds = []
    if await r.set("ops:throttle:low_stock", "1", nx=True, ex=1800):
        kinds.append("low_stock")
    if await r.set("ops:throttle:fx", "1", nx=True, ex=21600):
        kinds.append("fx")
    if not kinds:
        return 0
    from thor.platform.infra.commerce_admin_client import catalog_admin_client
    from thor.platform.infra.service_client import platform_client
    ptid = await platform_client.platform_tenant_id(None)
    result = await catalog_admin_client.request_json(
        "POST", "/internal/platform-admin/automation/run",
        json={"tenant_id": ptid, "kinds": kinds})
    log.info("shop ops automation finished kinds=%s actions=%s",
             kinds, result.get("actions", 0))
    return int(result.get("runs", 0))


async def cancel_unpaid_shop_orders() -> int:
    """超时未支付的商城订单自动取消并回补库存。"""
    from integration.commerce.legacy_service_client import order_client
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


def register_commerce_jobs(registry):
    """Register commerce jobs on the given registry. No-op if clients absent."""
    try:
        from integration.commerce.legacy_service_client import order_client  # noqa: F401
    except ImportError:
        return
    registry.register(registry.Job(
        "cancel_unpaid_shop_orders", cancel_unpaid_shop_orders, kind="tick"))
    registry.register(registry.Job(
        "scan_support_sla_breaches", scan_support_sla_breaches, kind="tick"))
    registry.register(registry.Job(
        "run_shop_ops_automations", run_shop_ops_automations, kind="tick"))
