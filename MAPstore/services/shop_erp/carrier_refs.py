"""Resolve ERP carrier references before crossing the Order boundary."""
from __future__ import annotations

from sqlalchemy import or_, select

from MAPstore.backend.domain.erp_models import ErpCarrier


async def resolve_carrier_code(db, tenant_id: str, carrier_ref: str) -> str:
    """Return the tenant-owned stable carrier code for an id/code reference.

    Fulfillment rows historically store ``ErpCarrier.id`` while Order and its
    adapter registry consume stable codes such as ``17track``.  Already-stable
    codes, deleted historical ids and free-form/manual carriers are preserved
    verbatim so this repair does not rewrite or make old shipments unshippable.
    """
    ref = str(carrier_ref or "").strip()
    if not ref:
        return ""
    row = await db.scalar(select(ErpCarrier).where(
        ErpCarrier.tenant_id == tenant_id,
        or_(ErpCarrier.id == ref, ErpCarrier.code == ref)))
    if row is None:
        return ref
    # Merchant-defined carrier codes are display/master-data identifiers.  The
    # Order service needs the stable adapter key so its own polling worker can
    # persist YunExpress scans even when the merchant named the record YT-US.
    api_type = str(row.api_type or "").strip().lower()
    if api_type in {"yuntu", "yunexpress"}:
        return "yunexpress"
    return str(row.code or ref).strip()
