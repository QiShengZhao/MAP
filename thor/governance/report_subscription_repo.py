"""3I6-2 订阅定义仓与 E1 通知 outbox 的窄适配。"""
from __future__ import annotations

from datetime import datetime
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from thor.domain.report_models import ReportSubscription
from thor.domain.models import uid


async def create_idempotent(db: AsyncSession, *, tenant_id: str, user_id: str,
                            report_type: str, channel: str, schedule: str,
                            parameters: dict, idempotency_key: str) -> tuple[ReportSubscription, bool]:
    existing = await db.scalar(select(ReportSubscription).where(
        ReportSubscription.tenant_id == tenant_id,
        ReportSubscription.idempotency_key == idempotency_key))
    if existing is not None:
        return existing, False
    target = await db.scalar(select(ReportSubscription).where(
        ReportSubscription.tenant_id == tenant_id,
        ReportSubscription.user_id == user_id,
        ReportSubscription.report_type == report_type,
        ReportSubscription.channel == channel))
    if target is not None:
        # Same target is a stable subscription identity; retries return it even if
        # the client regenerated its request key.
        return target, False
    row = ReportSubscription(id=uid(), tenant_id=tenant_id, user_id=user_id,
                             report_type=report_type, channel=channel,
                             schedule=schedule, parameters=parameters,
                             idempotency_key=idempotency_key)
    db.add(row)
    await db.flush()
    return row, True


async def list_subscriptions(db: AsyncSession, *, tenant_id: str) -> list[ReportSubscription]:
    return list((await db.scalars(select(ReportSubscription).where(
        ReportSubscription.tenant_id == tenant_id).order_by(ReportSubscription.created_at.desc()))).all())

