"""Stripe shop webhook retry safety."""

import pytest
from starlette.requests import Request


def _request(payload: bytes = b"{}") -> Request:
    async def receive():
        return {"type": "http.request", "body": payload, "more_body": False}

    return Request({
        "type": "http",
        "method": "POST",
        "path": "/internal/orders/payment/stripe-webhook",
        "headers": [(b"stripe-signature", b"sig")],
    }, receive)


@pytest.mark.asyncio
async def test_failed_stripe_handler_releases_claim_for_retry(monkeypatch):
    from MAPstore.backend.platform_services import payment
    from MAPstore.services.shop_order import api as order_api
    from MAPstore.services.shop_order import internal_api

    class Provider:
        def verify_webhook(self, payload, signature):
            return {"id": "evt_retry", "type": "checkout.session.completed"}

        def normalize_webhook_event(self, event):
            return {
                "kind": "checkout_completed",
                "event_id": "evt_retry",
                "order_ref": "SHOP-RETRY",
                "payment_ref": "pi_retry",
            }

    monkeypatch.setattr(payment, "instantiate_provider",
                        lambda name: Provider())

    claimed_ids = set()

    async def claim(req, db):
        if req.event_id in claimed_ids:
            return {"claimed": False}
        claimed_ids.add(req.event_id)
        return {"claimed": True}

    monkeypatch.setattr(internal_api, "claim_webhook_event", claim)

    calls = 0

    async def confirm(db, order_no, payment_ref):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("temporary order failure")
        return True

    monkeypatch.setattr(order_api, "confirm_shop_order", confirm)

    class DB:
        async def rollback(self):
            return None

        async def execute(self, statement):
            claimed_ids.discard("evt_retry")

        async def commit(self):
            return None

    db = DB()
    with pytest.raises(RuntimeError):
        await internal_api.stripe_webhook(_request(), db)
    response = await internal_api.stripe_webhook(_request(), db)

    assert response.status_code == 200
    assert calls == 2


@pytest.mark.asyncio
async def test_signed_stripe_event_without_id_fails_closed(monkeypatch):
    from MAPstore.backend.platform_services import payment
    from MAPstore.services.shop_order import internal_api

    class Provider:
        def verify_webhook(self, payload, signature):
            return {"type": "checkout.session.completed"}

        def normalize_webhook_event(self, event):
            return {
                "kind": "checkout_completed", "event_id": "",
                "order_ref": "SHOP-NO-ID", "payment_ref": "pi_no_id",
            }

    monkeypatch.setattr(payment, "instantiate_provider",
                        lambda name: Provider())
    response = await internal_api.stripe_webhook(_request(), object())
    assert response.status_code == 400
