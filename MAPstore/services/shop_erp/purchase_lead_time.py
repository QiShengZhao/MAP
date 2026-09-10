"""Commerce-owned purchase lead-time calculation.

This deliberately contains only the purchasing fact used when a merchant
confirms an order.  The overdue-patrol and Agent approval workflow remain an
optional extension and must not be imported by the default ERP service.
"""
from datetime import datetime, timedelta

from sqlalchemy import select

from MAPstore.backend.domain.erp_models import ErpSupplierOffer


DEFAULT_LEAD_TIME_DAYS = 7


def _now() -> datetime:
    return datetime.utcnow()


async def derive_expected_at(db, purchase_order) -> datetime:
    """Use the explicit ETA, supplier quote lead time, then a safe default."""
    if purchase_order.expected_at:
        return purchase_order.expected_at
    days = DEFAULT_LEAD_TIME_DAYS
    if purchase_order.supplier_offer_id:
        offer = await db.scalar(select(ErpSupplierOffer).where(
            ErpSupplierOffer.tenant_id == purchase_order.tenant_id,
            ErpSupplierOffer.id == purchase_order.supplier_offer_id))
        if offer and offer.lead_time_days > 0:
            days = offer.lead_time_days
    return _now() + timedelta(days=days)
