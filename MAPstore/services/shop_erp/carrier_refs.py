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
    return str(row.code or ref).strip() if row is not None else ref
