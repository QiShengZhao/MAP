"""Legacy Thor billing callbacks use the Order authority, never a local ORM."""

import json

import httpx
import pytest
from fastapi import HTTPException


@pytest.mark.asyncio
async def test_order_payment_bridge_fails_closed_without_owner_url(monkeypatch):
    from thor.core.config import settings
    from thor.platform.infra.order_payment_client import OrderPaymentClient

    monkeypatch.setattr(settings, "ORDER_SERVICE_URL", "")
    with pytest.raises(HTTPException) as exc:
        await OrderPaymentClient().confirm_payment("SHOP-1", "pay-1")
    assert exc.value.status_code == 503


@pytest.mark.asyncio
async def test_order_payment_bridge_forwards_confirmation_and_signed_stripe_bytes(monkeypatch):
    from thor.core.config import settings
    from thor.platform.infra import order_payment_client as bridge_module
    from thor.platform.infra.order_payment_client import OrderPaymentClient

    monkeypatch.setattr(settings, "ORDER_SERVICE_URL", "http://order:8000")
    monkeypatch.setenv("INTERNAL_TOKEN", "thor-internal-not-commerce")
    monkeypatch.setenv("THOR_COMMERCE_SERVICE_TOKEN", "service-secret")
    monkeypatch.setenv("THOR_COMMERCE_SERVICE_IDENTITY", "thor-payments")
    seen = []

    async def owner(request):
        seen.append(request)
        if request.url.path.endswith("/confirm"):
            return httpx.Response(200, json={"found": True})
        return httpx.Response(409, text="Conflicting delivery id")

    actual_client = httpx.AsyncClient

    def fake_client(*args, **kwargs):
        return actual_client(transport=httpx.MockTransport(owner), **kwargs)

    monkeypatch.setattr(bridge_module.httpx, "AsyncClient", fake_client)
    client = OrderPaymentClient()
    assert await client.confirm_payment("SHOP-1", "pay-1", tenant_id="t1")
    status, body = await client.stripe_webhook(b'{"raw": 1}', "sig-1")
    assert (status, body) == (409, "Conflicting delivery id")
    assert len(seen) == 2
    assert seen[0].url.path == "/internal/orders/payment/confirm"
    assert seen[0].headers["x-internal-token"] == "service-secret"
    assert seen[0].headers["x-service-identity"] == "thor-payments"
    assert json.loads(seen[0].read()) == {
        "order_no": "SHOP-1", "payment_ref": "pay-1", "tenant_id": "t1"}
    assert seen[1].url.path == "/internal/orders/payment/stripe-webhook"
    assert seen[1].headers["x-internal-token"] == "service-secret"
    assert seen[1].headers["x-service-identity"] == "thor-payments"
    assert seen[1].headers["stripe-signature"] == "sig-1"
    assert seen[1].read() == b'{"raw": 1}'
