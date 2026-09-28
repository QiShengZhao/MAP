"""Support-owned scheduled maintenance.

Only the support service touches SLA fields.  The platform scheduler invokes
this module through ``/internal/support/maintenance/sla-breaches``.
"""
from __future__ import annotations

from datetime import datetime
import logging

from sqlalchemy import select

from MAPstore.core.database import session_for
from MAPstore.core.db_bindings import SUPPORT
from MAPstore.core.maintenance import run_owned_maintenance
from MAPstore.backend.domain.support_models import SupportTicket
from MAPstore.services.shop_support import support_flow as flow

log = logging.getLogger("shop_support.maintenance")


async def sla_breach_tick() -> int | None:
    """Mark SLA breaches inside the Support authority, never Thor's scheduler."""
    async def work():
        async with session_for(SUPPORT) as db:
            return await scan_sla_breaches(
                db, now=datetime.utcnow().isoformat(), tenant_id="")

    return await run_owned_maintenance(
        "support.sla_breaches", work, interval_seconds=60,
        lease_seconds=900)


async def sla_breach_loop() -> None:
    import asyncio

    while True:
        try:
            await sla_breach_tick()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Support SLA tick failed")
        await asyncio.sleep(30)


async def scan_sla_breaches(db, *, now: str, tenant_id: str = "") -> int:
    try:
        current = datetime.fromisoformat((now or "").replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("now must be ISO datetime") from exc
    current = current.replace(tzinfo=None)
    stmt = select(SupportTicket).where(
        SupportTicket.status.in_(list(flow.ACTIVE_STATUSES)),
        SupportTicket.first_reply_at.is_(None),
        SupportTicket.sla_due_at.is_not(None),
        SupportTicket.sla_due_at < current,
        SupportTicket.sla_breached.is_(False),
    ).limit(200)
    if tenant_id:
        stmt = stmt.where(SupportTicket.tenant_id == tenant_id)
    rows = (await db.scalars(stmt)).all()
    for ticket in rows:
        ticket.sla_breached = True
        ticket.updated_at = current
        try:
            from MAPstore.backend.platform_services import shop_mail
            await shop_mail._send_admin(
                f"[MAP Shop] SLA 超时：{ticket.subject}",
                f"工单 {ticket.id} 已超过首响时限（{ticket.sla_due_at}），"
                f"优先级 {ticket.priority}，时区 {ticket.timezone}。")
        except Exception:
            # Alert delivery is best effort; the breach marker remains durable.
            pass
    if rows:
        await db.commit()
    return len(rows)
