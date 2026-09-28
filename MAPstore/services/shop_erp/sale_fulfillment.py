"""Recheck live evidence and the purchased delivery terms before physical handover."""
from fastapi import HTTPException
from sqlalchemy import or_, select
from MAPstore.runtime.catalog_client import CommerceCatalogClient as CatalogClient, catalog_client
from MAPstore.backend.domain.erp_models import ErpCarrier
from MAPstore.services.sale_policy import validate_sale_policy, policy
from MAPstore.services.shop_erp.carrier_routing import carrier_readiness, destination_country


async def validate_fulfillment_goods(db, tenant_id, detail, carrier_ref, selected_ids=None):
    country, flags = destination_country(detail), set()
    expanded = []
    physical_count = 0
    for parent in detail.get('items', []):
        expanded.append(parent)
        expanded.extend({**part, 'id':parent['id']} for part in parent.get('bundle_components', []))
    for item in expanded:
        if selected_ids and item['id'] not in selected_ids:
            continue
        snapshot = policy(item.get('sale_snapshot'))
        if snapshot.kind in {'digital', 'subscription'}:
            if selected_ids:
                raise HTTPException(409, 'nonphysical line cannot enter a parcel')
            continue
        physical_count += 1
        product = await catalog_client.product(tenant_id=tenant_id, product_id=item['product_id'], db=db)
        if not product:
            raise HTTPException(409, 'shipment product unavailable')
        cfg = validate_sale_policy(product, publishing=True)
        if cfg.markets and country not in cfg.markets:
            raise HTTPException(409, 'shipment destination is no longer approved')
        flags.update(cfg.shipping_flags)
        flags.update(snapshot.shipping_flags)
    if not physical_count:
        raise HTTPException(409, "parcel requires a physical order line")
    if flags:
        carrier = await db.scalar(select(ErpCarrier).where(ErpCarrier.tenant_id == tenant_id,
            or_(ErpCarrier.id == carrier_ref, ErpCarrier.code == carrier_ref)))
        if not carrier or not carrier_readiness(carrier, country, shipping_flags=flags).eligible:
            raise HTTPException(409, 'carrier is not approved for these goods and destination')
    return flags
