"""Order-owned maintenance jobs.

The platform scheduler only triggers these jobs through the internal RPC.  The
query, payment pre-check, state transition and stock compensation therefore
all run against the ORDER database in one service process.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

from sqlalchemy import exists, or_, select

from MAPstore.backend.domain.commerce_order_models import (
    Order, ShopFunnelEvent, ShopSession,
)
from MAPstore.backend.domain.order_models import CheckoutSaga
from MAPstore.core.database import session_for
from MAPstore.core.db_bindings import ORDER
from MAPstore.core.maintenance import run_owned_maintenance
from MAPstore.runtime.catalog_client import CommerceCatalogClient as CatalogClient, catalog_client
from MAPstore.runtime.erp_marketing_client import commerce_erp_marketing_client as erp_marketing_client
from MAPstore.services.shop_order import order_statemachine as osm
from MAPstore.services.shop_order.api import _restock_order, confirm_shop_order
from MAPstore.services.shop_common import platform_tenant_id

log = logging.getLogger("shop_order.maintenance")
SHOP_PAYMENT_TIMEOUT_MINUTES = 30


async def cancel_unpaid_tick() -> dict | None:
    """Owner-side scheduled payment precheck and timeout cancellation."""
    async def work():
        cutoff = datetime.utcnow() - timedelta(
            minutes=SHOP_PAYMENT_TIMEOUT_MINUTES)
        async with session_for(ORDER) as db:
            return await cancel_unpaid(db, cutoff.isoformat())

    return await run_owned_maintenance(
        "order.cancel_unpaid", work, interval_seconds=60,
        lease_seconds=900)


async def cancel_unpaid_loop() -> None:
    import asyncio

    while True:
        try:
            await cancel_unpaid_tick()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Order unpaid cancellation tick failed")
        await asyncio.sleep(30)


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
                if session.get('mode') == 'subscription':
                    from MAPstore.services.shop_order.subscriptions import reconcile_subscription_checkout
                    found = await reconcile_subscription_checkout(db, session)
                else:
                    found = await confirm_shop_order(
                        db, order.order_no, session.get("payment_intent") or "",
                        amount_cents=session.get("amount_total"), currency=session.get("currency"))
                if not found:
                    # A paid provider session with incomplete/mismatched money
                    # facts is an incident, not permission to cancel or mark
                    # paid. Leave it pending for the next reconciliation tick.
                    log.error("paid session reconciliation rejected: %s",
                              order.order_no)
                    continue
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


async def _release_saga_stock(db, saga: CheckoutSaga) -> None:
    """Release a reservation only after replaying its original intent."""
    if not saga.stock_lines:
        return
    rows = [{"product_id": row["product_id"],
             "variant_id": row.get("variant_id", ""),
             "qty": int(row["qty"])} for row in saga.stock_lines]
    result = await catalog_client.adjust_stock(
        rows, tenant_id=saga.tenant_id, release=True,
        idempotency_key=f"{saga.stock_operation_key}:release", db=db)
    if not result.get("ok"):
        raise RuntimeError("catalog checkout compensation rejected")


async def _replay_saga_reservation(db, saga: CheckoutSaga) -> None:
    """Make an uncertain reservation definite using its original idempotency keys."""
    for row in saga.stock_lines or []:
        result = await catalog_client.adjust_stock(
            [{"product_id": row["product_id"],
              "variant_id": row.get("variant_id", ""),
              "qty": int(row["qty"])}],
            tenant_id=saga.tenant_id,
            idempotency_key=row["idempotency_key"], db=db)
        if not result.get("ok"):
            raise RuntimeError("catalog checkout reservation replay rejected")


async def _recover_checkout_saga(db, saga: CheckoutSaga) -> None:
    """Finish or compensate one stale checkout intent without process memory."""
    order = None
    if saga.order_id:
        order = await db.scalar(select(Order).where(Order.id == saga.order_id))
    if order is None:
        order = await db.scalar(select(Order).where(
            Order.checkout_idempotency_key == saga.checkout_key))
    if order is not None:
        saga.status = "committed"
        saga.order_id = order.id
        saga.provider_ref = (order.stripe_session_id or order.waffo_session_id or "")
        saga.checkout_url = order.checkout_url or ""
        saga.last_error = ""
        await db.commit()
        return

    # A crash can happen after Catalog commits but before this checkpoint. A
    # replay first makes the reservation definite; the release then cannot
    # accidentally add stock for a line whose original request never landed.
    await _replay_saga_reservation(db, saga)
    if not saga.checkout_payload and not saga.provider_ref:
        saga.status = "compensated"
        saga.last_error = ""
        await db.commit()
        return

    if saga.status in {"started", "reserving", "inventory_reserved"}:
        await _release_saga_stock(db, saga)
        saga.status = "compensated"
        saga.last_error = ""
        await db.commit()
        return

    provider_name = (saga.payment_provider or "").lower()
    if provider_name != "stripe":
        # Waffo has no durable expire/refund adapter in this service. Keep the
        # reservation and make the incident explicit rather than releasing
        # stock while a provider-side checkout may still be payable.
        saga.status = "manual_review"
        saga.last_error = "orphan checkout provider requires manual review"
        await db.commit()
        return

    from MAPstore.backend.platform_services.payment import get_payment_provider
    provider = await get_payment_provider(db, "stripe")
    payload = saga.checkout_payload or {}
    if not saga.provider_ref:
        checkout = await provider.create_checkout(
            order_no=saga.order_no, currency=payload["currency"],
            items=payload["items"], success_url=payload["success_url"],
            cancel_url=payload.get("cancel_url", ""),
            country=payload.get("country", ""),
            shipping_fee_cents=int(payload.get("shipping_fee_cents", 0)),
            tax_cents=int(payload.get("tax_cents", 0)),
            allowed_countries=payload.get("allowed_countries", []),
            customer_email=payload.get("customer_email") or None,
            metadata=payload.get("metadata", {}),
            idempotency_key=payload["idempotency_key"])
        if not checkout.ok or not checkout.provider_ref:
            raise RuntimeError("orphan checkout recreation failed")
        saga.provider_ref = checkout.provider_ref
        saga.checkout_url = checkout.checkout_url or ""
        await db.commit()

    session = await provider.retrieve(saga.provider_ref)
    payment_status = str(session.get("payment_status") or "").lower()
    if payment_status == "paid":
        payment_ref = str(session.get("payment_intent") or "")
        if session.get('mode') == 'subscription':
            from MAPstore.backend.platform_services.stripe_shop import StripeShopClient
            from MAPstore.services.shop_order.subscriptions import ref, invoice_payment, invoice_subscription
            client = StripeShopClient()
            sid = ref(session.get('subscription'))
            subscription = await client.billing_request('GET', 'subscriptions', sid)
            if (subscription.get('metadata') or {}).get('order_no') != saga.order_no:
                raise RuntimeError('orphan subscription identity mismatch')
            if subscription.get('status') != 'canceled':
                cancelled = await client.billing_request('DELETE', 'subscriptions', sid,
                    idempotency_key=f'orphan-cancel:{saga.id}')
                if cancelled.get('status') != 'canceled':
                    raise RuntimeError('orphan subscription cancellation not confirmed')
            invoice = await client.billing_request('GET', 'invoices', ref(session.get('invoice')), params={'expand[]':'payments'})
            if invoice_subscription(invoice) != sid:
                raise RuntimeError('orphan invoice identity mismatch')
            payment_ref = invoice_payment(invoice)

        if not payment_ref:
            saga.status = "manual_review"
            saga.last_error = "paid orphan checkout has no payment reference"
            await db.commit()
            return
        refund = await provider.refund(
            payment_ref, idempotency_key=f"map-orphan-refund:{saga.id}")
        from MAPstore.services.shop_order.refund_service import (
            ensure_succeeded_refund,
        )
        await ensure_succeeded_refund(provider, refund)
    else:
        # Stripe returns ``status=expired`` on a replay after a successful
        # expire call. Treat that terminal state as success so a worker retry
        # never turns an already-compensated checkout into a permanent error.
        session_status = str(session.get("status") or "").lower()
        if session_status != "expired":
            expired = await provider.expire_checkout(saga.provider_ref)
            if not isinstance(expired, dict) or (
                    not expired.get("id") and
                    expired.get("status") != "expired"):
                raise RuntimeError("orphan checkout expiration was not confirmed")

    await _release_saga_stock(db, saga)
    saga.status = "compensated"
    saga.last_error = ""
    await db.commit()


async def reconcile_checkout_sagas(db, *, limit: int = 20,
                                   stale_after_minutes: int = 5) -> dict:
    """Recover committed/abandoned checkout intents and report outcomes."""
    now = datetime.utcnow()
    cutoff = now - timedelta(minutes=max(0, stale_after_minutes))
    active = ("started", "reserving", "inventory_reserved", "checkout_pending",
              "checkout_created", "failed", "reconciling")
    rows = (await db.scalars(select(CheckoutSaga).where(
        CheckoutSaga.status.in_(active),
        CheckoutSaga.available_at <= now,
        or_(CheckoutSaga.updated_at <= cutoff,
            CheckoutSaga.updated_at.is_(None))).with_for_update(skip_locked=True)
        .order_by(CheckoutSaga.created_at).limit(min(max(limit, 1), 100)))).all()
    recovered = failed = 0
    for saga in rows:
        saga.status = "reconciling"
        saga.attempts = int(saga.attempts or 0) + 1
        saga.updated_at = now
    if rows:
        await db.commit()
    for saga in rows:
        saga_id = saga.id
        try:
            await _recover_checkout_saga(db, saga)
            recovered += 1
        except Exception as exc:  # retain a durable retryable incident
            await db.rollback()
            current = await db.get(CheckoutSaga, saga_id)
            if current is None:
                continue
            current.status = "failed"
            current.last_error = str(exc)[:2000]
            current.available_at = datetime.utcnow() + timedelta(
                seconds=min(300, 2 ** min(int(current.attempts or 1), 8)))
            current.updated_at = datetime.utcnow()
            await db.commit()
            failed += 1
            log.exception("checkout saga recovery failed id=%s", saga.id)
    return {"scanned": len(rows), "recovered": recovered, "failed": failed}


async def checkout_saga_loop(interval: float = 30.0) -> None:
    """Continuously recover checkout side effects after process/DB failures."""
    import asyncio

    while True:
        try:
            async with session_for(ORDER) as db:
                await reconcile_checkout_sagas(db)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("checkout saga recovery loop failed")
        await asyncio.sleep(interval)


async def publish_abandoned_checkouts(db, *, now: datetime | None = None,
                                      min_age_minutes: int = 60,
                                      limit: int = 100) -> dict:
    """Publish consent-aware abandoned-checkout triggers idempotently.

    A checkout is considered abandoned only after it has remained unpaid for
    the configured delay. Successful publication is marked in the Order
    database with a server-authored funnel event; an ERP outage leaves no
    marker, so the next tick retries safely. ERP's tenant/event-key constraint
    is the final duplicate guard if a crash lands between RPC and local commit.
    """
    current = now or datetime.utcnow()
    cutoff = current - timedelta(minutes=max(5, min_age_minutes))
    marker_exists = exists(select(ShopFunnelEvent.id).where(
        ShopFunnelEvent.tenant_id == Order.seller_tenant_id,
        ShopFunnelEvent.event == "abandoned_checkout",
        ShopFunnelEvent.order_id == Order.id))
    rows = (await db.scalars(select(Order).where(
        Order.status == "pending_payment",
        Order.created_at <= cutoff,
        Order.guest_email != "",
        Order.seller_tenant_id != "",
        ~marker_exists,
    ).order_by(Order.created_at).limit(min(max(limit, 1), 500)))).all()
    published = failed = 0
    attribution_tenant = await platform_tenant_id(db)
    for order in rows:
        session_id = (order.marketing_session_id or "")[:64]
        session = None
        if session_id:
            session = await db.scalar(select(ShopSession).where(
                ShopSession.tenant_id == attribution_tenant,
                ShopSession.session_id == session_id))
        address = order.address or {}
        try:
            await erp_marketing_client.ingest_event({
                "tenant_id": order.seller_tenant_id,
                "event_type": "abandoned_checkout",
                "event_key": f"order:{order.id}:abandoned_checkout",
                "customer_id": order.user_id or "",
                "session_id": session_id,
                "order_id": order.id,
                "email": order.guest_email,
                "name": str(address.get("name") or ""),
                "properties": {
                    "order_no": order.order_no,
                    "value_cents": int(order.total_cents or 0),
                    "currency": order.currency,
                    "country": str(address.get("country") or ""),
                    "utm_source": session.last_utm_source if session else "",
                    "utm_medium": session.last_utm_medium if session else "",
                    "utm_campaign": session.last_utm_campaign if session else "",
                    "abandoned_at": current.isoformat(),
                },
            })
        except Exception:  # noqa: BLE001 - retry on the next scheduler tick
            failed += 1
            log.exception("abandoned checkout publication failed order=%s",
                          order.order_no)
            continue
        db.add(ShopFunnelEvent(
            tenant_id=order.seller_tenant_id,
            event="abandoned_checkout", session_id=session_id,
            order_id=order.id, path="/checkout", env="prod",
            meta={"source": "server_scheduler",
                  "value_cents": int(order.total_cents or 0)},
            utm_source=session.last_utm_source if session else "",
            utm_medium=session.last_utm_medium if session else "",
            utm_campaign=session.last_utm_campaign if session else "",
            referrer=session.referrer if session else "",
            device=session.device if session else "",
            country=session.country if session else ""))
        await db.commit()
        published += 1
    return {"scanned": len(rows), "published": published,
            "failed": failed}


async def abandoned_checkout_loop() -> None:
    """Continuously turn stale unpaid checkouts into ERP Flow triggers."""
    import asyncio
    from MAPstore.core.config import settings

    interval = max(30, settings.SHOP_ABANDONED_CHECKOUT_POLL_SECONDS)
    while True:
        try:
            async with session_for(ORDER) as db:
                await publish_abandoned_checkouts(
                    db,
                    min_age_minutes=settings.SHOP_ABANDONED_CHECKOUT_MINUTES)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("abandoned checkout loop failed")
        await asyncio.sleep(interval)
