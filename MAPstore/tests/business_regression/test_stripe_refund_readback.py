from copy import deepcopy

import pytest

from MAPstore.services.shop_order import stripe_refund_readback as readback


def event(total=100):
    return {'created': 30, 'livemode': False, 'data': {'object': {
        'id': 'ch_refund', 'payment_intent': 'pi_refund', 'currency': 'usd',
        'amount_refunded': total}}}


def refund(ref='re_first', amount=100, created=10):
    return {'id': ref, 'charge': 'ch_refund', 'payment_intent': 'pi_refund',
            'currency': 'usd', 'status': 'succeeded', 'amount': amount, 'created': created}


def install(monkeypatch, pages):
    class Client:
        async def list_charge_refunds(self, charge, *, starting_after=''):
            assert charge == 'ch_refund'
            return pages[starting_after]
    monkeypatch.setattr(readback, 'StripeShopClient', Client)


@pytest.mark.asyncio
async def test_missing_inline_details_use_real_page_order_and_signed_prefix(monkeypatch):
    rows = [refund('re_later', 50, 40), refund('re_second', 60, 20), refund('re_first', 40, 10)]
    install(monkeypatch, {'': {'data': rows[:2], 'has_more': True},
                         're_second': {'data': rows[2:], 'has_more': False}})
    source = event()
    before = deepcopy(source)
    assert await readback.refunds_for_signed_charge(source) == [
        {'id': 're_first', 'amount': 40, 'cumulative': 40},
        {'id': 're_second', 'amount': 60, 'cumulative': 100}]
    assert source == before


@pytest.mark.asyncio
@pytest.mark.parametrize('change', [
    {'charge': 'ch_other'}, {'payment_intent': 'pi_other'}, {'currency': 'eur'},
    {'status': 'pending'}, {'amount': True}, {'amount': 90}, {'created': 40},
])
async def test_mismatched_or_incomplete_refunds_fail_closed(monkeypatch, change):
    install(monkeypatch, {'': {'data': [{**refund(), **change}], 'has_more': False}})
    with pytest.raises(RuntimeError):
        await readback.refunds_for_signed_charge(event())


@pytest.mark.asyncio
@pytest.mark.parametrize('event_type', ['charge.refunded', 'refund.created', 'refund.updated'])
async def test_missing_details_link_existing_receipt_without_second_refund(db_session, monkeypatch, event_type):
    from datetime import datetime
    from MAPstore.backend.domain.commerce_order_models import Order, PaymentRefundReceipt
    from MAPstore.backend.platform_services import payment
    from MAPstore.services.shop_order import internal_api
    from MAPstore.tests.business_regression.test_stripe_webhook_receipts import _VerifiedRefundProvider, _request

    order = Order(tenant_id='readback-seller', user_id='readback-buyer',
                  order_no='SHOP-READBACK', status='refunded', total_cents=100,
                  refunded_cents=100, currency='USD', payment_provider='stripe', payment_ref='pi_refund')
    db_session.add(order)
    await db_session.flush()
    receipt = PaymentRefundReceipt(tenant_id=order.tenant_id, provider='stripe',
        provider_refund_id='re_first', order_id=order.id, order_no=order.order_no,
        payment_ref=order.payment_ref, amount_cents=100, cumulative_refunded_cents=100,
        currency='USD', idempotency_key='map-refund-readback', status='succeeded',
        source='order_execution', provider_verified_at=datetime.utcnow())
    db_session.add(receipt)
    await db_session.commit()
    source = {**event(), 'id': 'evt_readback', 'type': 'charge.refunded'}
    source['data']['object']['amount'] = 100
    install(monkeypatch, {'': {'data': [refund()], 'has_more': False}})
    provider = _VerifiedRefundProvider(source)
    if event_type != 'charge.refunded':
        charge = {**source['data']['object'], 'livemode': False}
        source = {'id': 'evt_readback', 'type': event_type, 'livemode': False,
                  'created': 30, 'data': {'object': refund()}}
        async def get_charge(self, _id):
            return charge
        monkeypatch.setattr(readback.StripeShopClient, 'get_charge', get_charge, raising=False)
        from MAPstore.backend.platform_services.payment.stripe import StripePaymentProvider
        provider = _VerifiedRefundProvider(source)
        provider.normalize_webhook_event = StripePaymentProvider().normalize_webhook_event
    monkeypatch.setattr(payment, 'instantiate_provider', lambda _: provider)
    assert (await internal_api.stripe_webhook(_request(b'original-signed-event'), db_session)).status_code == 200
    await db_session.refresh(receipt)
    await db_session.refresh(order)
    assert receipt.verified_webhook_event_id == 'evt_readback'
    assert order.refunded_cents == 100
