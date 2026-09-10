"""Release evidence requires persisted owner facts, not JSON assertions."""
from copy import deepcopy
import pytest
from backend.scripts.commerce_delivery_receipts import owner_url, verify_receipts
from backend.scripts import collect_commerce_delivery_evidence as collector


def example():
    facts = dict(order_id='o1', order_no='SHOP-1', currency='USD', country='US',
                 total_cents=100, checkout_session_id='cs_1', payment_intent_id='pi_1',
                 payment_event_id='evt_paid', refund_event_id='evt_refund',
                 refund_id='re_1', service_code='YUN1', tracking_number='YT1')
    order = dict(id='o1', order_no='SHOP-1', currency='USD', country='US',
                 total_cents=100, refunded_cents=100, status='refunded', paid_at='time',
                 seller_tenant_id='seller1', payment_provider='stripe', payment_ref='pi_1',
                 stripe_session_id='cs_1')
    webhook = dict(order_id='o1', order_no='SHOP-1', payment_ref='pi_1', verified_at='time', processed_at='time',
                   payload_sha256='a'*64, processing_outcome='processed', duplicate_count=1,
                   delivery_count=2, payload_mismatch_count=0, checkout_session_id='cs_1')
    payment = dict(webhook, event_id='evt_paid', event_type='checkout.session.completed')
    refunded = dict(webhook, event_id='evt_refund', event_type='charge.refunded')
    refund = dict(order_id='o1', order_no='SHOP-1', payment_ref='pi_1', provider_refund_id='re_1',
                  amount_cents=100, cumulative_refunded_cents=100, currency='USD',
                  status='succeeded', provider_verified_at='time',
                  verified_webhook_event_id='evt_refund', webhook_verified_at='time')
    booking = dict(order_id='o1', tenant_id='seller1', customer_order_no='SHOP-1',
                   destination_country='US', service_code='YUN1', tracking_no='YT1',
                   payload_sha256='b'*64, status='accepted', provider_accepted_at='time')
    return facts, dict(order=[order], webhooks=[payment, refunded], refunds=[refund], bookings=[booking])


def test_complete_owner_receipts_match():
    verify_receipts(*example())


@pytest.mark.parametrize('group,key,value', [
    ('order', 'status', 'paid'), ('order', 'refunded_cents', 0),
    ('order', 'payment_ref', 'pi_other'), ('order', 'country', 'CA'),
    ('webhooks', 'verified_at', None), ('webhooks', 'duplicate_count', 0),
    ('webhooks', 'payload_mismatch_count', 1), ('webhooks', 'processing_outcome', 'ignored'),
    ('webhooks', 'checkout_session_id', 'cs_other'),
    ('refunds', 'amount_cents', 99), ('refunds', 'verified_webhook_event_id', ''),
    ('bookings', 'tenant_id', 'other-seller'), ('bookings', 'destination_country', 'CA'),
    ('bookings', 'payload_sha256', ''), ('bookings', 'status', 'pending'),
])
def test_self_asserted_success_cannot_override_owner_failure(group, key, value):
    facts, records = example()
    records[group][0][key] = value
    with pytest.raises(ValueError):
        verify_receipts(facts, records)


@pytest.mark.parametrize('group', ['order', 'webhooks', 'refunds', 'bookings'])
def test_missing_receipts_fail_closed(group):
    facts, records = example()
    records[group] = []
    with pytest.raises(ValueError):
        verify_receipts(facts, records)


def test_owner_urls_never_fall_back_to_agent_or_expose_credentials(monkeypatch):
    monkeypatch.delenv('ORDER_DATABASE_ADMIN_URL', raising=False)
    monkeypatch.setenv('DATABASE_URL', 'postgresql+asyncpg://root:private@host/agent_platform')
    with pytest.raises(ValueError, match='ORDER_DATABASE_ADMIN_URL'):
        owner_url('order')
    monkeypatch.setenv('ORDER_DATABASE_ADMIN_URL', 'postgresql+asyncpg://root:private@host/agent_platform')
    with pytest.raises(ValueError) as error:
        owner_url('order')
    assert 'private' not in str(error.value)
    monkeypatch.setenv('ORDER_DATABASE_ADMIN_URL', 'postgresql+asyncpg://reader:private@host/shop_order')
    assert owner_url('order').endswith('/shop_order')


@pytest.mark.asyncio
async def test_collector_rejects_missing_real_receipts_before_provider_io(monkeypatch):
    async def read(_):
        return {'order': []}
    monkeypatch.setattr(collector, 'read_receipts', read)
    with pytest.raises(ValueError, match='owner order is missing'):
        await collector.collect('o1', 'https://shop.test.example', 'sandbox')


@pytest.mark.asyncio
async def test_collector_requires_live_provider_reverification(monkeypatch):
    _, records = example()
    async def read(_):
        return deepcopy(records)
    class Client:
        @classmethod
        def from_settings(cls):
            return cls()
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        async def track(self, _):
            return {'events': [{'status': 'in_transit'}]}
    async def fail_provider(*args):
        raise SystemExit('provider readback failed')
    monkeypatch.setattr(collector, 'read_receipts', read)
    monkeypatch.setattr(collector.gate, 'YunExpressClient', Client)
    monkeypatch.setattr(collector.gate, 'verify_provider_facts', fail_provider)
    with pytest.raises(SystemExit, match='provider readback failed'):
        await collector.collect('o1', 'https://shop.test.example', 'sandbox')


@pytest.mark.asyncio
async def test_release_gate_rejects_missing_owner_receipts_before_provider(monkeypatch):
    from backend.scripts import commerce_delivery_receipts as receipts
    async def missing(_):
        return {'order': []}
    async def must_not_call(*args):
        raise AssertionError('provider-only evidence must not bypass owners')
    monkeypatch.setattr(receipts, 'read_receipts', missing)
    monkeypatch.setattr(collector.gate, 'verify_provider_facts', must_not_call)
    facts, _ = example()
    with pytest.raises(SystemExit, match='owner order evidence missing'):
        await collector.gate.verify_release_facts(facts, 'sandbox')
