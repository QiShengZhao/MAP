"""Order-owned payment refund workflow.

The platform used to host this helper.  Keeping it beside the Order service
ensures refund state, settlement reversal and restocking use the ORDER
session, while the platform remains a transport/authentication facade.
"""
from fastapi import HTTPException


async def execute_order_refund(db, order, amount_cents: int = 0,
                               restock: bool = True, *,
                               goods_cents: int | None = None) -> tuple[dict, bool]:
    from MAPstore.backend.platform_services.payment import get_payment_provider
    from MAPstore.services.shop_order.api import (
        _restock_order, _unshipped_units, refund_settlement,
    )
    from MAPstore.services.shop_order import order_statemachine as osm

    pay_id = order.payment_ref or order.waffo_order_id or ""
    provider_name = order.payment_provider or (
        "stripe" if pay_id.startswith("pi_") else "")
    provider = await get_payment_provider(db, provider_name)
    if not pay_id or provider.provider == "stub":
        raise HTTPException(400, "payment channel does not support online refund")
    already = int(getattr(order, "refunded_cents", 0) or 0)
    remaining = int(order.total_cents or 0) - already
    if remaining <= 0:
        raise HTTPException(409, "order already fully refunded")
    partial = bool(amount_cents and amount_cents < remaining)
    if amount_cents and amount_cents > remaining:
        raise HTTPException(400, "refund amount exceeds refundable balance")
    refund = await provider.refund(
        pay_id, amount_cents=amount_cents if partial else 0)
    this_refund = amount_cents if partial else remaining
    was_unshipped = await _unshipped_units(db, order) > 0
    order.refunded_cents = already + this_refund
    from MAPstore.backend.platform_services.shop_tax import creditable_tax_cents
    tax_room = max(0, int(order.tax_cents or 0)
                   - int(order.refunded_tax_cents or 0))
    order.refunded_tax_cents = int(order.refunded_tax_cents or 0) + min(
        tax_room, creditable_tax_cents(order, this_refund,
                                       goods_cents=goods_cents))
    await refund_settlement(db, order, this_refund,
                            event_key=str(order.refunded_cents),
                            goods_cents=goods_cents)
    if partial:
        if order.status != osm.PARTIALLY_REFUNDED:
            try:
                await osm.transition(db, order, osm.PARTIALLY_REFUNDED,
                                     reason="partial refund")
            except (osm.InvalidOrderTransition, osm.StaleOrderTransition) as exc:
                raise HTTPException(409, f"order changed concurrently: {exc}") from exc
        return refund, False
    try:
        await osm.transition(db, order, osm.REFUNDED, reason="admin refund")
    except (osm.InvalidOrderTransition, osm.StaleOrderTransition) as exc:
        raise HTTPException(409, f"order changed concurrently: {exc}") from exc
    if was_unshipped and restock:
        await _restock_order(db, order)
        return refund, True
    return refund, False
