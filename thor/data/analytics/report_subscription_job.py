"""3I6-2 报表订阅发送器：生成标准报表后写入 E1 通知 outbox。"""
from __future__ import annotations

import json
import logging
from datetime import datetime

from sqlalchemy import select

from thor.data.analytics.reports import report_service
from thor.domain.report_models import ReportSubscription
from thor_platform import db as db_mod
from thor_platform.db_bindings import SUPPORT
from thor.scheduling import registry

log = logging.getLogger("report-subscriptions")


async def dispatch_report_subscriptions(db=None) -> int:
    owns = db is None
    context = db_mod.session_for(SUPPORT) if owns else None
    if owns:
        db = await context.__aenter__()
    try:
        today = datetime.utcnow().date()
        rows = (await db.scalars(select(ReportSubscription).where(
            ReportSubscription.enabled.is_(True),
            (ReportSubscription.last_sent_at.is_(None)) |
            (ReportSubscription.last_sent_at < datetime.combine(today, datetime.min.time()))
        ).order_by(ReportSubscription.created_at).limit(100))).all()
        if not rows:
            return 0
        try:
            from thor.platform.infra.erp_notification_client import erp_notification_client
        except ImportError:
            log.warning("erp_notification_client unavailable; skipping report subscription dispatch")
            return 0
        sent = 0
        for sub in rows:
            try:
                params = dict(sub.parameters or {})
                if sub.report_type == "merchant_daily":
                    report = await report_service.daily(sub.tenant_id, **params)
                elif sub.report_type == "conversion_funnel":
                    report = await report_service.funnel(sub.tenant_id, **params)
                elif sub.report_type == "inventory_turnover":
                    report = await report_service.inventory_turnover(sub.tenant_id, **params)
                else:
                    log.warning("unknown report subscription type=%s id=%s", sub.report_type, sub.id)
                    continue
                messages = await erp_notification_client.enqueue(
                    tenant_id=sub.tenant_id, user_id=sub.user_id,
                    recipient=str(params.pop("recipient", "")),
                    subject=f"MAP 标准报表 · {sub.report_type}",
                    body=json.dumps(report, ensure_ascii=False, default=str),
                    idempotency_key=f"report:{sub.id}:{today.isoformat()}",
                    channel=sub.channel,
                    payload={"kind": "report_subscription", "subscription_id": sub.id,
                             "report": report})
                if messages:
                    sub.last_sent_at = datetime.utcnow()
                    sent += 1
            except Exception:  # noqa: BLE001
                log.exception("report subscription failed id=%s", sub.id)
        await db.commit()
        return sent
    finally:
        if owns:
            await context.__aexit__(None, None, None)


async def report_subscription_tick() -> None:
    try:
        count = await dispatch_report_subscriptions()
        if count:
            log.info("enqueued %d subscribed reports", count)
    except Exception:  # noqa: BLE001
        log.exception("report subscription tick failed")


registry.register(registry.Job("report_subscription_tick", report_subscription_tick, kind="tick"))
