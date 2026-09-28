"""Durable evidence and replay behavior for Shop Stripe webhooks."""
import hashlib
from datetime import datetime

import pytest
from sqlalchemy import select
from starlette.requests import Request

from MAPstore.backend.domain.commerce_order_models import (
    Order,
    PaymentRefundReceipt,
    ProcessedWebhookEvent,
)


def _request(payload: bytes) -> Request:
    async def receive():
        return {"type": "http.request", "body": payload,
                "more_body": False}

    return Request({
        "type": "http",
        "method": "POST",
        "path": "/internal/orders/payment/stripe-webhook",
        "headers": [(b"stripe-signature", b"valid-signature")],
    }, receive)


def _checkout_event(event_id: str = "evt_receipt_1") -> dict:
    return {
        "id": event_id,
        "type": "checkout.session.completed",
        "data": {"object": {
            "id": "cs_receipt_1",
            "payment_intent": "pi_receipt_1",
            "metadata": {"order_no": "SHOP-RECEIPT-1"},
        }},
    }


class _VerifiedCheckoutProvider:
    def verify_webhook(self, _payload, _signature):
        return _checkout_event()

    def normalize_webhook_event(self, event):
        return {
            "kind": "checkout_completed",
            "event_id": event["id"],
            "order_ref": "SHOP-RECEIPT-1",
            "payment_ref": "pi_receipt_1",
            "amount_cents": 100,
            "currency": "USD",
        }


def _refund_event(*, event_id: str, refund_id: str,
                  payment_ref: str = "pi_refund_evidence") -> dict:
    return {
        "id": event_id,
        "type": "charge.refunded",
        "data": {"object": {
            "id": "ch_refund_evidence",
            "payment_intent": payment_ref,
            "amount": 100,
            "amount_refunded": 100,
            "currency": "USD",
            "refunds": {"data": [{"id": refund_id, "amount": 100}]},
        }},
    }


class _VerifiedRefundProvider:
    def __init__(self, event: dict):
        self.event = event

    def verify_webhook(self, _payload, _signature):
        return self.event

    def normalize_webhook_event(self, event):
        obj = event["data"]["object"]
        return {
            "kind": "refund",
            "event_id": event["id"],
            "payment_ref": obj["payment_intent"],
            "amount_cents": obj["amount_refunded"],
            "total_cents": obj["amount"],
        }


@pytest.mark.asyncio
async def test_signed_stripe_receipt_records_correlation_and_replays(
        db_session, monkeypatch):
    """A valid delivery gets one immutable receipt; replays only count."""
    from MAPstore.backend.platform_services import payment
    from MAPstore.services.shop_order import api as order_api
    from MAPstore.services.shop_order import internal_api

    order = Order(tenant_id="tenant-receipt", user_id="buyer-receipt",
                  order_no="SHOP-RECEIPT-1", total_cents=100,
                  currency="USD", payment_ref="pi_receipt_1")
    db_session.add(order)
    await db_session.commit()

    monkeypatch.setattr(payment, "instantiate_provider",
                        lambda _name: _VerifiedCheckoutProvider())
    calls = 0

    async def confirm(_db, _order_no, _payment_ref, **_facts):
        nonlocal calls
        calls += 1
        return True

    monkeypatch.setattr(order_api, "confirm_shop_order", confirm)
    payload = b'{"fixture":"verified-checkout"}'

    assert (await internal_api.stripe_webhook(_request(payload), db_session)
            ).status_code == 200
    receipt = await db_session.get(ProcessedWebhookEvent,
                                   ("stripe_shop", "evt_receipt_1"))
    assert receipt is not None
    assert receipt.verified_at is not None
    assert receipt.payload_sha256 == hashlib.sha256(payload).hexdigest()
    assert receipt.event_type == "checkout.session.completed"
    assert receipt.order_id == order.id
    assert receipt.order_no == order.order_no
    assert receipt.checkout_session_id == "cs_receipt_1"
    assert receipt.payment_ref == "pi_receipt_1"
    assert receipt.refund_ref == ""
    assert receipt.processing_outcome == "processed"
    assert (receipt.delivery_count, receipt.duplicate_count,
            receipt.payload_mismatch_count) == (1, 0, 0)

    # Same verified provider event is acknowledged but cannot repeat payment
    # confirmation. The database counters, not in-memory state, retain proof.
    assert (await internal_api.stripe_webhook(_request(payload), db_session)
            ).status_code == 200
    await db_session.refresh(receipt)
    assert calls == 1
    assert (receipt.delivery_count, receipt.duplicate_count,
            receipt.payload_mismatch_count) == (2, 1, 0)

    # A provider must not reuse an event id with different bytes. Keep the
    # first digest/correlation immutable and make the anomaly observable.
    changed_payload = b'{"fixture":"changed-body"}'
    assert (await internal_api.stripe_webhook(
        _request(changed_payload), db_session)).status_code == 200
    await db_session.refresh(receipt)
    assert calls == 1
    assert receipt.payload_sha256 == hashlib.sha256(payload).hexdigest()
    assert (receipt.delivery_count, receipt.duplicate_count,
            receipt.payload_mismatch_count) == (3, 2, 1)


@pytest.mark.asyncio
async def test_signed_refund_receipt_resolves_payment_and_refund_references(
        db_session):
    from MAPstore.services.shop_order import internal_api

    order = Order(tenant_id="tenant-refund-receipt", user_id="buyer-refund",
                  order_no="SHOP-REFUND-RECEIPT", total_cents=100,
                  payment_ref="pi_refund_receipt")
    db_session.add(order)
    await db_session.commit()
    payload = b'{"fixture":"refund"}'
    event = {
        "id": "evt_refund_receipt",
        "type": "charge.refunded",
        "data": {"object": {
            "id": "ch_refund_receipt",
            "payment_intent": "pi_refund_receipt",
            "refunds": {"data": [
                {"id": "re_older"}, {"id": "re_latest"},
            ]},
        }},
    }
    norm = {
        "event_id": event["id"], "order_ref": "",
        "payment_ref": "pi_refund_receipt",
    }

    claimed = await internal_api.claim_webhook_event(
        await internal_api._stripe_receipt_claim(event, norm, payload,
                                                  db_session),
        db_session)
    assert claimed["claimed"] is True
    receipt = await db_session.get(ProcessedWebhookEvent,
                                   ("stripe_shop", event["id"]))
    assert receipt.order_id == order.id
    assert receipt.payment_ref == "pi_refund_receipt"
    assert receipt.refund_ref == "re_latest"
    assert receipt.verified_at is not None


@pytest.mark.asyncio
async def test_signed_refund_webhook_writes_one_verified_transaction_receipt(
        db_session, monkeypatch):
    """A signed provider refund moves money only with its exact receipt facts."""
    from MAPstore.backend.platform_services import payment
    from MAPstore.services.shop_order import internal_api

    order = Order(tenant_id="tenant-webhook-refund", user_id="buyer-refund",
                  order_no="SHOP-WEBHOOK-REFUND", status="paid",
                  total_cents=100, currency="USD", payment_provider="stripe",
                  payment_ref="pi_refund_evidence")
    db_session.add(order)
    await db_session.commit()
    order_id = order.id
    event = _refund_event(event_id="evt_refund_evidence",
                          refund_id="re_refund_evidence")
    monkeypatch.setattr(payment, "instantiate_provider",
                        lambda _name: _VerifiedRefundProvider(event))

    payload = b'{"fixture":"signed-refund-evidence"}'
    assert (await internal_api.stripe_webhook(_request(payload), db_session)
            ).status_code == 200
    receipt = await db_session.scalar(select(PaymentRefundReceipt).where(
        PaymentRefundReceipt.order_id == order_id))
    assert receipt is not None
    assert (receipt.provider, receipt.provider_refund_id, receipt.payment_ref,
            receipt.amount_cents, receipt.cumulative_refunded_cents,
            receipt.currency, receipt.status, receipt.source,
            receipt.verified_webhook_event_id) == (
                "stripe", "re_refund_evidence", "pi_refund_evidence",
                100, 100, "USD", "succeeded", "provider_webhook",
                "evt_refund_evidence")
    assert receipt.provider_verified_at is not None
    assert receipt.webhook_verified_at is not None
    await db_session.refresh(order)
    assert (order.status, order.refunded_cents) == ("refunded", 100)

    # Provider replay is delivery evidence only; it cannot create a second
    # Order receipt or add another local refund.
    assert (await internal_api.stripe_webhook(_request(payload), db_session)
            ).status_code == 200
    assert len((await db_session.scalars(select(PaymentRefundReceipt).where(
        PaymentRefundReceipt.order_id == order_id))).all()) == 1


@pytest.mark.asyncio
async def test_signed_refund_webhook_links_existing_execution_receipt(
        db_session, monkeypatch):
    """Webhook proof links a local receipt instead of overwriting it."""
    from MAPstore.backend.platform_services import payment
    from MAPstore.services.shop_order import internal_api

    order = Order(tenant_id="tenant-webhook-link", user_id="buyer-link",
                  order_no="SHOP-WEBHOOK-LINK", status="refunded",
                  total_cents=100, refunded_cents=100, currency="USD",
                  payment_provider="stripe", payment_ref="pi_refund_evidence")
    db_session.add(order)
    await db_session.flush()
    receipt = PaymentRefundReceipt(
        tenant_id=order.tenant_id, provider="stripe",
        provider_refund_id="re_refund_link", order_id=order.id,
        order_no=order.order_no, payment_ref=order.payment_ref,
        amount_cents=100, cumulative_refunded_cents=100, currency="USD",
        idempotency_key="map-refund-local-link", status="succeeded",
        source="order_execution")
    db_session.add(receipt)
    await db_session.commit()
    event = _refund_event(event_id="evt_refund_link", refund_id="re_refund_link")
    monkeypatch.setattr(payment, "instantiate_provider",
                        lambda _name: _VerifiedRefundProvider(event))

    assert (await internal_api.stripe_webhook(
        _request(b'{"fixture":"signed-refund-link"}'), db_session)
    ).status_code == 200
    await db_session.refresh(receipt)
    assert receipt.source == "order_execution"
    assert receipt.idempotency_key == "map-refund-local-link"
    assert receipt.verified_webhook_event_id == "evt_refund_link"
    assert receipt.webhook_verified_at is not None


@pytest.mark.asyncio
async def test_failed_signed_delivery_is_retained_then_reclaimed_for_retry(
        db_session, monkeypatch):
    from MAPstore.backend.platform_services import payment
    from MAPstore.services.shop_order import api as order_api
    from MAPstore.services.shop_order import internal_api

    order = Order(tenant_id="tenant-retry-receipt", user_id="buyer-retry",
                  order_no="SHOP-RECEIPT-1", total_cents=100,
                  currency="USD", payment_ref="pi_receipt_1")
    db_session.add(order)
    await db_session.commit()
    monkeypatch.setattr(payment, "instantiate_provider",
                        lambda _name: _VerifiedCheckoutProvider())
    attempts = 0

    async def flaky_confirm(_db, _order_no, _payment_ref, **_facts):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("temporary order failure")
        return True

    monkeypatch.setattr(order_api, "confirm_shop_order", flaky_confirm)
    payload = b'{"fixture":"retry"}'
    with pytest.raises(RuntimeError, match="temporary order failure"):
        await internal_api.stripe_webhook(_request(payload), db_session)

    receipt = await db_session.get(ProcessedWebhookEvent,
                                   ("stripe_shop", "evt_receipt_1"))
    assert receipt.verified_at is not None
    assert receipt.processing_outcome == "retryable_failure"
    assert (receipt.delivery_count, receipt.duplicate_count) == (1, 0)
    assert receipt.last_error == "handler_failed"

    assert (await internal_api.stripe_webhook(_request(payload), db_session)
            ).status_code == 200
    await db_session.refresh(receipt)
    assert attempts == 2
    assert receipt.processing_outcome == "processed"
    assert (receipt.delivery_count, receipt.duplicate_count) == (2, 1)


@pytest.mark.asyncio
async def test_stale_processing_receipt_is_reclaimed_but_fresh_duplicates_are_not(
        db_session):
    """A crash between business commit and receipt finish cannot strand E2E."""
    from MAPstore.services.shop_order import internal_api

    payload = b'{"fixture":"stale-processing"}'
    digest = hashlib.sha256(payload).hexdigest()
    stale_at = datetime.utcnow() - internal_api._WEBHOOK_PROCESSING_LEASE
    db_session.add(ProcessedWebhookEvent(
        provider="stripe_shop", event_id="evt_stale_processing",
        event_type="checkout.session.completed", payload_sha256=digest,
        verified_at=stale_at, processing_outcome="processing",
        processing_started_at=stale_at,
    ))
    await db_session.commit()

    result = await internal_api.claim_webhook_event(
        internal_api.WebhookClaimIn(
            provider="stripe_shop", event_id="evt_stale_processing",
            event_type="checkout.session.completed", payload_sha256=digest,
            verified_at=datetime.utcnow(),
        ), db_session)
    assert result == {
        "claimed": True,
        "duplicate": True,
        "reclaimed": True,
        "reclaimed_stale_processing": True,
    }
    receipt = await db_session.get(ProcessedWebhookEvent,
                                   ("stripe_shop", "evt_stale_processing"))
    assert receipt.processing_outcome == "processing"
    assert receipt.processing_started_at > stale_at
    assert (receipt.delivery_count, receipt.duplicate_count) == (2, 1)

    # Fresh delivery windows remain exclusively held by the first processor.
    fresh_result = await internal_api.claim_webhook_event(
        internal_api.WebhookClaimIn(
            provider="stripe_shop", event_id="evt_stale_processing",
            event_type="checkout.session.completed", payload_sha256=digest,
            verified_at=datetime.utcnow(),
        ), db_session)
    assert fresh_result["claimed"] is False
    await db_session.refresh(receipt)
    assert (receipt.delivery_count, receipt.duplicate_count) == (3, 2)


@pytest.mark.asyncio
async def test_invalid_signature_never_creates_verified_receipt(
        db_session, monkeypatch):
    from MAPstore.backend.platform_services import payment
    from MAPstore.backend.platform_services.payment import PaymentError
    from MAPstore.services.shop_order import internal_api

    class RejectedProvider:
        def verify_webhook(self, _payload, _signature):
            raise PaymentError("invalid webhook signature")

    monkeypatch.setattr(payment, "instantiate_provider",
                        lambda _name: RejectedProvider())
    response = await internal_api.stripe_webhook(
        _request(b'{"fixture":"bad-signature"}'), db_session)
    assert response.status_code == 400
    assert await db_session.get(ProcessedWebhookEvent,
                                ("stripe_shop", "evt_receipt_1")) is None
