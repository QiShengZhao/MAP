"""Stripe Billing authority: read current remote state, keep immutable invoice identity.

Webhook order is not trusted. Each event re-reads the current subscription and
invoice, so delayed past-due events cannot overwrite a successful renewal.
"""
from __future__ import annotations

import time
from fastapi import HTTPException
from sqlalchemy import select
from MAPstore.backend.domain.commerce_order_models import Order, OrderItem, ShopSubscription, ShopSubscriptionInvoice
from MAPstore.backend.platform_services.stripe_shop import StripeShopClient


def ref(value):
    return str(value.get('id') or '') if isinstance(value, dict) else str(value or '')


def invoice_subscription(invoice):
    return ref(((invoice.get('parent') or {}).get('subscription_details') or {}).get('subscription') or invoice.get('subscription'))


def invoice_payment(invoice):
    payments = (invoice.get('payments') or {}).get('data') or []
    for row in payments:
        payment = row.get('payment') or {}
        if row.get('status') == 'paid' and payment.get('type') == 'payment_intent':
            return ref(payment.get('payment_intent'))
    return ref(invoice.get('payment_intent'))


async def record_invoice(db, order, sid, invoice):
    iid = ref(invoice)
    if invoice_subscription(invoice) != sid or not iid.startswith('in_'):
        raise HTTPException(409, 'subscription invoice identity mismatch')
    row = await db.get(ShopSubscriptionInvoice, iid)
    if row and (row.order_id != order.id or row.subscription_ref != sid):
        raise HTTPException(409, 'invoice already belongs to another order')
    if not row:
        row = ShopSubscriptionInvoice(id=iid, tenant_id=order.tenant_id, order_id=order.id, subscription_ref=sid)
        db.add(row)
    row.status = str(invoice.get('status') or '')
    row.amount_paid = int(invoice.get('amount_paid') or 0)
    row.currency = str(invoice.get('currency') or '').upper()
    row.payment_ref = invoice_payment(invoice)
    url = str(invoice.get('hosted_invoice_url') or '')
    row.hosted_invoice_url = url if url.startswith('https://invoice.stripe.com/') else ''
    return row


async def sync_subscription(db, order, sid: str, client=None):
    client = client or StripeShopClient()
    # Serialize readback and writes per order; an older API request cannot
    # finish after a newer one and restore stale entitlement state.
    await db.execute(select(Order.id).where(Order.id == order.id).with_for_update())
    remote = await client.billing_request('GET', 'subscriptions', sid)
    if (remote.get('metadata') or {}).get('order_no') != order.order_no:
        raise HTTPException(409, 'subscription order identity mismatch')
    item = await db.scalar(select(OrderItem).where(OrderItem.order_id == order.id))
    if not item or (item.sale_snapshot or {}).get('kind') != 'subscription':
        raise HTTPException(409, 'order is not a subscription')
    row = await db.scalar(select(ShopSubscription).where(ShopSubscription.order_id == order.id))
    if row and row.provider_ref != sid:
        raise HTTPException(409, 'subscription already bound')
    if row is None:
        row = ShopSubscription(tenant_id=order.tenant_id, order_id=order.id,
            provider_ref=sid, customer_ref=ref(remote.get('customer')))
        db.add(row)
    row.status = str(remote.get('status') or 'incomplete')
    row.cancel_at_period_end = bool(remote.get('cancel_at_period_end') or remote.get('cancel_at'))
    periods = [int(x.get('current_period_end') or 0) for x in (remote.get('items') or {}).get('data', [])]
    row.period_end = min(periods) if periods else int(remote.get('current_period_end') or 0)
    row.latest_invoice = ref(remote.get('latest_invoice'))
    row.latest_invoice_paid = False
    if row.latest_invoice:
        invoice = await client.billing_request('GET', 'invoices', row.latest_invoice, params={'expand[]': 'payments'})
        recorded = await record_invoice(db, order, sid, invoice)
        row.latest_invoice_paid = invoice.get('status') == 'paid' and not recorded.refunded_cents
    await db.flush()
    return row


async def handle_subscription_event(db, event):
    kind = event.get('type') or ''
    obj = (event.get('data') or {}).get('object') or {}
    checkout = kind in {'checkout.session.completed', 'checkout.session.async_payment_succeeded'} and obj.get('mode') == 'subscription'
    sid = ref(obj.get('subscription')) if checkout else (ref(obj) if kind.startswith('customer.subscription.') else invoice_subscription(obj) if kind.startswith('invoice.') else '')
    if kind in {'charge.refunded', 'refund.created', 'refund.updated', 'charge.dispute.created'}:
        payment_id = ref(obj.get('payment_intent'))
        invoice_row = await db.scalar(select(ShopSubscriptionInvoice).where(ShopSubscriptionInvoice.payment_ref == payment_id)) if payment_id else None
        if invoice_row:
            client = StripeShopClient()
            payment = await client.billing_request('GET', 'payment_intents', payment_id, params={'expand[]':'latest_charge'})
            charge = payment.get('latest_charge') or {}
            if not isinstance(charge, dict):
                raise HTTPException(409, 'subscription refund readback unavailable')
            if str(payment.get('currency') or '').upper() != invoice_row.currency:
                raise HTTPException(409, 'subscription refund currency mismatch')
            invoice_row.refunded_cents = int(charge.get('amount_refunded') or 0)
            row = await db.scalar(select(ShopSubscription).where(ShopSubscription.order_id == invoice_row.order_id).with_for_update())
            if row and (invoice_row.refunded_cents or charge.get('disputed')):
                row.access_hold = True
                row.latest_invoice_paid = False
                if row.status != 'canceled':
                    await client.billing_request('POST', 'subscriptions', row.provider_ref,
                        data={'cancel_at_period_end':'true'}, idempotency_key=f'refund-stop-renewal:{row.order_id}')
                await db.commit()
            # The normal one-time refund handler must also reconcile the initial order.
        return False
    if not sid:
        return False
    client = StripeShopClient()
    remote = await client.billing_request('GET', 'subscriptions', sid)
    order_no = (remote.get('metadata') or {}).get('order_no') or ''
    if not order_no.startswith('SHOP-'):
        return False
    order = await db.scalar(select(Order).where(Order.order_no == order_no))
    if not order:
        raise HTTPException(409, 'subscription order is not committed yet')
    if checkout:
        session = await client.get_session(ref(obj))
        if session.get('id') != order.stripe_session_id or ref(session.get('subscription')) != sid:
            raise HTTPException(409, 'subscription checkout mismatch')
        if session.get('payment_status') == 'paid':
            invoice = await client.billing_request('GET', 'invoices', ref(session.get('invoice')), params={'expand[]':'payments'})
            if invoice.get('status') != 'paid' or invoice_subscription(invoice) != sid:
                raise HTTPException(409, 'initial invoice is not paid')
            if (int(invoice.get('amount_paid') or 0) != int(session.get('amount_total') or 0)
                    or str(invoice.get('currency') or '').lower() != str(session.get('currency') or '').lower()):
                raise HTTPException(409, 'initial invoice amount or currency mismatch')
            pi = invoice_payment(invoice)
            if not pi.startswith('pi_'):
                raise HTTPException(409, 'initial invoice payment reference missing')
            from MAPstore.services.shop_order.api import confirm_shop_order
            if not await confirm_shop_order(db, order.order_no, pi,
                    amount_cents=int(session.get('amount_total') or 0), currency=str(session.get('currency') or '').upper()):
                raise HTTPException(409, 'initial subscription payment mismatch')
            await record_invoice(db, order, sid, invoice)
    elif kind.startswith('invoice.'):
        invoice = await client.billing_request('GET', 'invoices', ref(obj), params={'expand[]':'payments'})
        await record_invoice(db, order, sid, invoice)
    await sync_subscription(db, order, sid, client)
    await db.commit()
    return True


async def require_subscription_access(db, order_id):
    row = await db.scalar(select(ShopSubscription).where(ShopSubscription.order_id == order_id))
    if not row or row.access_hold or row.status != 'active' or not row.latest_invoice_paid or row.period_end <= int(time.time()):
        raise HTTPException(403, 'subscription has no current paid access')
    return row


def subscription_public(row):
    return {'status': row.status, 'period_end': row.period_end,
            'cancel_at_period_end': row.cancel_at_period_end,
            'access_active': not row.access_hold and row.status == 'active' and row.latest_invoice_paid and row.period_end > int(time.time())}


async def reconcile_subscription_checkout(db, session):
    """Reconcile a session already fetched from Stripe by the owning service."""
    if session.get('mode') != 'subscription' or session.get('payment_status') != 'paid':
        return False
    # This envelope is only dispatch context for API-read facts; it is never
    # inserted as a webhook receipt or represented as signed delivery evidence.
    return await handle_subscription_event(db, {'type':'checkout.session.completed', 'data':{'object':session}})
