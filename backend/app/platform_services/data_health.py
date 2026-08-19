"""关键业务表数据健康：区分绿地未开张 vs 管道应有数据却为空。"""
from __future__ import annotations

from sqlalchemy import func, select

from app.domain.models import (BillingAccount, Order, ProductReview,
                               RefundRequest, ReturnRequest, RiskIncident,
                               RiskRule, TrackingEvent, UsageRecord)


async def data_health_report(db) -> dict:
    """返回关键表行数与告警建议。"""
    from MAPstore.services.shop_order import order_statemachine as osm
    paid = await db.scalar(select(func.count()).select_from(Order).where(
        Order.is_test.is_(False),
        Order.status.in_(list(osm.PAID_STATUSES))))
    greenfield = int(paid or 0) == 0

    counts = {
        "billing_accounts": await db.scalar(
            select(func.count()).select_from(BillingAccount)) or 0,
        "risk_rules": await db.scalar(
            select(func.count()).select_from(RiskRule)) or 0,
        "risk_incidents": await db.scalar(
            select(func.count()).select_from(RiskIncident)) or 0,
        "usage_records": await db.scalar(
            select(func.count()).select_from(UsageRecord)) or 0,
        "tracking_events": await db.scalar(
            select(func.count()).select_from(TrackingEvent)) or 0,
        "product_reviews": await db.scalar(
            select(func.count()).select_from(ProductReview)) or 0,
        "return_requests": await db.scalar(
            select(func.count()).select_from(ReturnRequest)) or 0,
        "refund_requests": await db.scalar(
            select(func.count()).select_from(RefundRequest)) or 0,
    }

    alerts = []
    # 租户开张后应有 billing 行；绿地也至少应有平台租户账单骨架
    if counts["billing_accounts"] == 0:
        alerts.append({
            "table": "billing_accounts",
            "severity": "critical" if not greenfield else "warning",
            "message": "无计费账户；注册时应自动 seed billing_accounts",
        })
    if counts["risk_rules"] == 0:
        alerts.append({
            "table": "risk_rules",
            "severity": "warning",
            "message": "无风控规则基线；建议 seed 默认规则",
        })
    # 已有成交却无 usage / tracking 才像管道断裂
    if not greenfield and counts["usage_records"] == 0:
        alerts.append({
            "table": "usage_records",
            "severity": "critical",
            "message": "已有成交但 usage_records=0，疑似用量上报管道断裂",
        })
    if not greenfield and counts["tracking_events"] == 0:
        alerts.append({
            "table": "tracking_events",
            "severity": "warning",
            "message": "已有成交但尚无物流事件；若已发货则检查 Track17 轮询",
        })

    return {
        "store_status": "greenfield" if greenfield else "active",
        "counts": {k: int(v) for k, v in counts.items()},
        "alerts": alerts,
        "ok": not any(a["severity"] == "critical" for a in alerts),
    }
