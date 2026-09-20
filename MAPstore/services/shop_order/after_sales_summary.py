"""Seller-scoped after-sales application facts owned by shop-order."""
from sqlalchemy import and_, func, or_, select

from MAPstore.backend.domain.commerce_order_models import (
    Order, RefundRequest, ReturnRequest,
)


def _seller_order_filter(tenant_id: str):
    """Include seller-owned orders and the documented legacy fallback."""
    return or_(
        Order.seller_tenant_id == tenant_id,
        and_(Order.seller_tenant_id == "", Order.tenant_id == tenant_id),
    )


async def _group_statuses(db, model, tenant_id: str) -> dict[str, int]:
    rows = (await db.execute(
        select(model.status, func.count())
        .join(Order, Order.id == model.order_id)
        .where(_seller_order_filter(tenant_id))
        .group_by(model.status)
    )).all()
    return {str(status or "unknown"): int(count) for status, count in rows}


def _section(statuses: dict[str, int], *, pending_status: str) -> dict:
    total = sum(statuses.values())
    return {
        "pending": int(statuses.get(pending_status, 0)),
        "approved": int(statuses.get("approved", 0)),
        "rejected": int(statuses.get("rejected", 0)),
        "total": int(total),
        "by_status": statuses,
    }


async def summarize_after_sales(db, tenant_id: str) -> dict:
    """Return only real RefundRequest/ReturnRequest state facts.

    Payment refund receipts and Order.status are intentionally not queried:
    they describe settlement and order lifecycle, not buyer applications.
    ``requested`` is the ReturnRequest equivalent of a pending application.
    """
    refund_statuses = await _group_statuses(db, RefundRequest, tenant_id)
    return_statuses = await _group_statuses(db, ReturnRequest, tenant_id)
    refunds = _section(refund_statuses, pending_status="pending")
    returns = _section(return_statuses, pending_status="requested")
    return {
        "refund_requests": refunds,
        "return_requests": returns,
        "pending_total": refunds["pending"] + returns["pending"],
    }
