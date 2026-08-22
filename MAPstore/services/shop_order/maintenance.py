"""Order-owned maintenance jobs.

The platform scheduler only triggers these jobs through the internal RPC.  The
query, payment pre-check, state transition and stock compensation therefore
all run against the ORDER database in one service process.
"""
from __future__ import annotations

import logging
from datetime import datetime

from sqlalchemy import select

from MAPstore.backend.domain.commerce_order_models import Order
from MAPstore.services.shop_order import order_statemachine as osm
from MAPstore.services.shop_order.api import _restock_order, confirm_shop_order

log = logging.getLogger("shop_order.maintenance")


def _parse_cutoff(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat((value or "").replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("cutoff must be ISO datetime") from exc
    return parsed.replace(tzinfo=None)


async def cancel_unpaid(db, cutoff: str) -> dict:
    """Cancel timed-out unpaid orders, confirming genuinely paid sessions.

    Payment-provider errors are intentionally left pending so the next
    scheduler tick retries them.  No platform session is accepted here.
    """
    cutoff_dt = _parse_cutoff(cutoff)
    cancelled = confirmed = 0
    rows = (await db.scalars(select(Order).where(
        Order.status == "pending_payment",
        Order.created_at < cutoff_dt))).all()
    for order in rows:
        if order.stripe_session_id:
            from MAPstore.backend.platform_services.payment import (
                PaymentError, get_payment_provider)
            try:
                acquirer = await get_payment_provider(
                    db, order.payment_provider or "stripe")
                session = await acquirer.retrieve(order.stripe_session_id)
            except PaymentError:
                log.warning("payment pre-check failed, retry next tick: %s",
                            order.order_no)
                continue
            if session.get("payment_status") == "paid":
                await confirm_shop_order(
                    db, order.order_no, session.get("payment_intent") or "")
                confirmed += 1
                continue
        try:
            await osm.transition(db, order, osm.CANCELLED,
                                 reason="payment timeout")
        except osm.StaleOrderTransition:
            log.info("timeout cancel raced, order already moved: %s",
                     order.order_no)
            continue
        await _restock_order(db, order)
        cancelled += 1
    if cancelled or confirmed:
        await db.commit()
    return {"cancelled": cancelled, "confirmed": confirmed}
