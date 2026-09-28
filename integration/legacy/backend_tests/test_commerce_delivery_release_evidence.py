"""Real delivery evidence must be provider-bound, not a self-asserted JSON file."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import httpx
import pytest


ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "MAPstore/scripts/verify_commerce_delivery_e2e.py"
RELEASE_GATE = ROOT / "MAPstore/scripts/shop_release_gate.sh"
SPEC = importlib.util.spec_from_file_location("commerce_delivery_gate", SCRIPT)
assert SPEC and SPEC.loader
GATE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(GATE)


def _set_environment(monkeypatch, *, mode: str = "sandbox"):
    values = {
        "SHOP_BASE_URL": "https://shop.test.example",
        "STRIPE_SHOP_KEY": "sk_test_evidence",
        "STRIPE_SHOP_WEBHOOK_SECRET": "whsec_evidence",
        "YUNEXPRESS_APP_ID": "app",
        "YUNEXPRESS_APP_SECRET": "secret",
        "YUNEXPRESS_SOURCE_KEY": "source",
        "YUNEXPRESS_API_BASE": "https://openapi-sbx.yunexpress.cn",
        "COMMERCE_DELIVERY_E2E_MODE": mode,
        "VITE_USE_MOCK": "0",
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)


def _valid():
    return {
        "schema": "map.commerce-delivery-e2e.v2",
        "target": "https://shop.test.example",
        "mode": "sandbox",
        "mock_used": False,
        "result": "passed",
        "order": {
            "id": "order-1", "order_no": "SHOP-ORDER-1",
            "country": "US", "currency": "USD", "total_cents": 1999,
        },
        "payment": {
            "checkout_session_id": "cs_test_provider_value",
            "payment_intent_id": "pi_test_provider_value",
            "webhook_event_id": "evt_payment_provider_value",
            "webhook_signature_verified": True,
            "webhook_idempotent_replay_verified": True,
            "order_status_after_webhook": "paid",
        },
        "carrier_products": [{
            "code": "YT-SERVICE-1", "bound": True, "countries": ["US", "CA"],
        }],
        "fulfillment": {
            "order_id": "order-1", "provider_order_reference": "SHOP-ORDER-1",
            "service_code": "YT-SERVICE-1", "tracking_number": "YT1234567890",
            "label_ready": True, "tracking_events": [{"status": "in_transit"}],
        },
        "refund": {
            "provider_refund_id": "re_test_provider_value",
            "payment_intent_id": "pi_test_provider_value",
            "webhook_event_id": "evt_refund_provider_value",
            "amount_refunded_cents": 1999,
            "order_status_after_refund": "refunded",
            "webhook_signature_verified": True,
        },
    }


def _stripe_transport(*, refund_status: str = "succeeded"):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/checkout/sessions/cs_test_provider_value":
            return httpx.Response(200, json={
                "id": "cs_test_provider_value", "mode": "payment",
                "payment_status": "paid", "payment_intent": "pi_test_provider_value",
                "amount_total": 1999, "currency": "usd", "livemode": False,
                "metadata": {"order_no": "SHOP-ORDER-1"},
            })
        if path == "/v1/events/evt_payment_provider_value":
            return httpx.Response(200, json={
                "id": "evt_payment_provider_value", "livemode": False,
                "type": "checkout.session.completed",
                "data": {"object": {
                    "id": "cs_test_provider_value",
                    "payment_intent": "pi_test_provider_value",
                }},
            })
        if path == "/v1/refunds/re_test_provider_value":
            return httpx.Response(200, json={
                "id": "re_test_provider_value", "charge": "ch_provider_value",
                "payment_intent": "pi_test_provider_value", "status": refund_status,
                "amount": 1999, "currency": "usd",
            })
        if path == "/v1/events/evt_refund_provider_value":
            return httpx.Response(200, json={
                "id": "evt_refund_provider_value", "livemode": False,
                "type": "charge.refunded",
                "data": {"object": {
                    "id": "ch_provider_value",
                    "payment_intent": "pi_test_provider_value", "amount_refunded": 1999,
                }},
            })
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def _yun_transport():
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/openapi/oauth2/token":
            return httpx.Response(200, json={
                "success": True,
                "data": {"accessToken": "provider-token", "expiresIn": 3600},
            })
        if path == "/v1/order/info/get":
            return httpx.Response(200, json={
                "success": True, "data": {"waybill_number": "YT1234567890"},
            })
        if path == "/v1/order/label/get":
            return httpx.Response(200, json={
                "success": True, "data": {"base64String": "provider-label"},
            })
        if path == "/v1/track-service/info/get":
            return httpx.Response(200, json={
                "success": True,
                "data": {"events": [{"status": "in_transit", "event_time": "2026-09-04"}]},
            })
        if path == "/v1/basic-data/products/getlist":
            assert dict(request.url.params) == {"country_code": "US"}
            return httpx.Response(200, json={
                "success": True, "data": [{"product_code": "YT-SERVICE-1"}],
            })
        if path == "/v1/basic-data/countries/getlist":
            return httpx.Response(200, json={
                "success": True, "data": [{"country_code": "US"}],
            })
        return httpx.Response(404)

    return httpx.MockTransport(handler)


@pytest.mark.asyncio
@pytest.mark.parametrize('wrong_id', [False, True])
async def test_signed_refund_object_must_match_provider_refund(monkeypatch, wrong_id):
    _set_environment(monkeypatch)
    base = _stripe_transport()
    def handler(request):
        response = base.handle_request(request)
        if request.url.path == '/v1/events/evt_refund_provider_value':
            response = httpx.Response(200, json={
                'id': 'evt_refund_provider_value', 'livemode': False, 'type': 'refund.created',
                'data': {'object': {'id': 're_other' if wrong_id else 're_test_provider_value',
                    'charge': 'ch_provider_value', 'payment_intent': 'pi_test_provider_value',
                    'status': 'succeeded', 'amount': 1999, 'currency': 'usd'}}})
        return response
    facts = GATE.validate(_valid(), 'https://shop.test.example', 'sandbox')
    if wrong_id:
        with pytest.raises(SystemExit, match='signed refund facts mismatch'):
            await GATE.verify_stripe(facts, 'sandbox', transport=httpx.MockTransport(handler))
    else:
        await GATE.verify_stripe(facts, 'sandbox', transport=httpx.MockTransport(handler))


def test_environment_binds_stripe_and_yunexpress_to_same_mode(monkeypatch):
    _set_environment(monkeypatch)
    assert GATE.validate_environment() == ("https://shop.test.example", "sandbox")

    monkeypatch.setenv("STRIPE_SHOP_KEY", "sk_live_wrong_environment")
    with pytest.raises(SystemExit, match="sandbox evidence requires"):
        GATE.validate_environment()

    monkeypatch.setenv("STRIPE_SHOP_KEY", "sk_test_restored")
    monkeypatch.setenv("YUNEXPRESS_API_BASE", "https://openapi.yunexpress.cn")
    with pytest.raises(SystemExit, match="matching official YunExpress"):
        GATE.validate_environment()


def test_v1_self_asserted_bundle_is_rejected():
    evidence = _valid()
    evidence["schema"] = "map.commerce-delivery-e2e.v1"
    with pytest.raises(SystemExit, match="unsupported evidence schema"):
        GATE.validate(evidence, "https://shop.test.example", "sandbox")


@pytest.mark.asyncio
async def test_complete_bundle_must_match_provider_readback(monkeypatch):
    _set_environment(monkeypatch)
    facts = GATE.validate(_valid(), "https://shop.test.example", "sandbox")
    await GATE.verify_provider_facts(
        facts,
        "sandbox",
        stripe_transport=_stripe_transport(),
        yun_transport=_yun_transport(),
    )


@pytest.mark.asyncio
async def test_pending_provider_refund_cannot_pass_release_evidence(monkeypatch):
    _set_environment(monkeypatch)
    facts = GATE.validate(_valid(), "https://shop.test.example", "sandbox")
    with pytest.raises(SystemExit, match="refund is not succeeded"):
        await GATE.verify_provider_facts(
            facts,
            "sandbox",
            stripe_transport=_stripe_transport(refund_status="pending"),
            yun_transport=_yun_transport(),
        )


def test_main_emits_success_only_after_full_release_verifier(monkeypatch, tmp_path, capsys):
    _set_environment(monkeypatch)
    evidence_path = tmp_path / "evidence.json"
    evidence_path.write_text(json.dumps(_valid()))
    calls = []

    async def verified(facts, mode, **_kwargs):
        calls.append((facts["order_no"], mode))

    monkeypatch.setattr(GATE, "verify_release_facts", verified)
    GATE.main([str(evidence_path)])
    result = json.loads(capsys.readouterr().out)
    assert calls == [("SHOP-ORDER-1", "sandbox")]
    assert result["provider_refetched"] is True
    assert result["owner_receipts_verified"] is True
    assert result["mode"] == "sandbox"


def test_unbound_country_or_fulfillment_reference_is_rejected():
    evidence = _valid()
    evidence["order"]["country"] = "DE"
    with pytest.raises(SystemExit, match="not covered"):
        GATE.validate(evidence, "https://shop.test.example", "sandbox")

    evidence = _valid()
    evidence["fulfillment"]["provider_order_reference"] = "SHOP-SOMEONE-ELSE"
    with pytest.raises(SystemExit, match="reference must match"):
        GATE.validate(evidence, "https://shop.test.example", "sandbox")


def test_payment_webhook_label_tracking_and_refund_are_all_required():
    cases = (
        (("payment", "webhook_signature_verified"), False, "signature"),
        (("payment", "webhook_idempotent_replay_verified"), False, "idempotency"),
        (("fulfillment", "label_ready"), False, "label"),
        (("fulfillment", "tracking_events"), [], "tracking"),
        (("refund", "amount_refunded_cents"), 500, "equal order total"),
        (("refund", "webhook_signature_verified"), False, "signature"),
    )
    for path, bad_value, reason in cases:
        evidence = _valid()
        evidence[path[0]][path[1]] = bad_value
        with pytest.raises(SystemExit, match=reason):
            GATE.validate(evidence, "https://shop.test.example", "sandbox")


def test_release_gate_cannot_bypass_provider_refetch():
    verifier = SCRIPT.read_text()
    release_gate = RELEASE_GATE.read_text()
    assert "/v1/checkout/sessions/" in verifier
    assert "/v1/refunds/" in verifier
    assert "client.order_info(" in verifier
    assert "client.label(" in verifier
    assert "client.track(" in verifier
    assert "COMMERCE_DELIVERY_E2E_MODE" in release_gate
    assert "verify_commerce_delivery_e2e.py" in release_gate
    assert "--validate-only" not in verifier
    assert "client.create_order(" not in verifier
    assert "client.cancel_order(" not in verifier
