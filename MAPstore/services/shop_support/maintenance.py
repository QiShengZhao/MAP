"""Support-owned scheduled maintenance.

Only the support service touches SLA fields.  The platform scheduler invokes
this module through ``/internal/support/maintenance/sla-breaches``.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import select

from MAPstore.backend.domain.support_models import SupportTicket
from MAPstore.services.shop_support import support_flow as flow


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
