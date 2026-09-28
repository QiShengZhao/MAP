#!/usr/bin/env python3
"""Fail-closed, read-only evidence gate for payment -> delivery -> refund.

The submitted JSON is only a set of references.  A passing result additionally
requires read-back of the same Checkout Session, Stripe events/refund, and
YunExpress order/label/tracking/product/country facts from the configured
provider environment.  This script never creates or mutates provider objects.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx


ROOT = Path(__file__).resolve().parents[2]
MAPSTORE_BACKEND = ROOT / "MAPstore" / "backend"
if str(MAPSTORE_BACKEND) not in sys.path:
    sys.path.insert(0, str(MAPSTORE_BACKEND))

from platform_services.stripe_shop import STRIPE_API_VERSION  # noqa: E402
from platform_services.yunexpress_client import YunExpressClient  # noqa: E402


REQUIRED_ENV = (
    "SHOP_BASE_URL",
    "STRIPE_SHOP_KEY",
    "STRIPE_SHOP_WEBHOOK_SECRET",
    "YUNEXPRESS_APP_ID",
    "YUNEXPRESS_APP_SECRET",
    "YUNEXPRESS_SOURCE_KEY",
    "YUNEXPRESS_API_BASE",
    "COMMERCE_DELIVERY_E2E_MODE",
)
FORBIDDEN_MARKERS = ("mock", "fake", "fixture", "placeholder", "simulated")
STRIPE_API_BASE = "https://api.stripe.com"
YUNEXPRESS_BASES = {
    "sandbox": "https://openapi-sbx.yunexpress.cn",
    "production": "https://openapi.yunexpress.cn",
}


def fail(message: str) -> None:
    raise SystemExit(f"commerce delivery e2e gate: {message}")


def expect(value: object, message: str) -> None:
    if not value:
        fail(message)


def nonempty_string(value: object, field: str) -> str:
    text = str(value or "").strip()
    if not text:
        fail(f"evidence field {field} is required")
    return text


def require_provider_id(value: object, field: str, prefix: str = "") -> str:
    text = nonempty_string(value, field)
    if any(marker in text.lower() for marker in FORBIDDEN_MARKERS):
        fail(f"{field} contains a non-provider marker")
    if prefix and not text.startswith(prefix):
        fail(f"{field} must be a provider identifier beginning with {prefix}")
    if prefix and not re.fullmatch(r"[A-Za-z0-9_]+", text):
        fail(f"{field} contains invalid provider identifier characters")
    return text


def load_evidence(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        fail(f"cannot read valid JSON evidence: {exc}")
    if not isinstance(value, dict):
        fail("evidence root must be an object")
    return value


def validate_environment() -> tuple[str, str]:
    missing = [name for name in REQUIRED_ENV if not os.getenv(name, "").strip()]
    if missing:
        fail("missing required environment: " + ",".join(missing))
    if os.getenv("VITE_USE_MOCK", "").strip() not in ("", "0"):
        fail("VITE_USE_MOCK must be disabled")

    target = os.environ["SHOP_BASE_URL"].rstrip("/")
    parsed = urlparse(target)
    if parsed.scheme != "https" or not parsed.netloc:
        fail("SHOP_BASE_URL must be an explicit HTTPS target")
    if parsed.hostname in {"localhost", "127.0.0.1", "::1"}:
        fail("SHOP_BASE_URL must not be localhost")

    mode = os.environ["COMMERCE_DELIVERY_E2E_MODE"].strip().lower()
    if mode not in YUNEXPRESS_BASES:
        fail("COMMERCE_DELIVERY_E2E_MODE must be sandbox or production")
    stripe_key = os.environ["STRIPE_SHOP_KEY"]
    key_is_test = stripe_key.startswith(("sk_test_", "rk_test_"))
    key_is_live = stripe_key.startswith(("sk_live_", "rk_live_"))
    if not (key_is_test or key_is_live):
        fail("STRIPE_SHOP_KEY does not look like a Stripe secret/restricted key")
    if mode == "sandbox" and not key_is_test:
        fail("sandbox evidence requires a Stripe test-mode key")
    if mode == "production" and not key_is_live:
        fail("production evidence requires a Stripe live-mode key")
    if not os.environ["STRIPE_SHOP_WEBHOOK_SECRET"].startswith("whsec_"):
        fail("STRIPE_SHOP_WEBHOOK_SECRET does not look like a webhook secret")

    yun_base = os.environ["YUNEXPRESS_API_BASE"].rstrip("/")
    if yun_base != YUNEXPRESS_BASES[mode]:
        fail(f"{mode} evidence requires the matching official YunExpress endpoint")
    return target, mode


def validate(evidence: dict[str, Any], target: str, mode: str) -> dict[str, Any]:
    if evidence.get("schema") != "map.commerce-delivery-e2e.v2":
        fail("unsupported evidence schema")
    if evidence.get("target") != target:
        fail("evidence target does not match SHOP_BASE_URL")
    if str(evidence.get("mode") or "").strip().lower() != mode:
        fail("evidence mode does not match runtime mode")
    if evidence.get("mock_used") is not False:
        fail("evidence must explicitly state mock_used=false")
    if evidence.get("result") != "passed":
        fail("evidence result is not passed")

    order = evidence.get("order")
    payment = evidence.get("payment")
    fulfillment = evidence.get("fulfillment")
    refund = evidence.get("refund")
    if not all(isinstance(value, dict) for value in (order, payment, fulfillment, refund)):
        fail("order/payment/fulfillment/refund evidence objects are required")
    assert isinstance(order, dict) and isinstance(payment, dict)
    assert isinstance(fulfillment, dict) and isinstance(refund, dict)

    order_id = nonempty_string(order.get("id"), "order.id")
    order_no = nonempty_string(order.get("order_no"), "order.order_no")
    currency = nonempty_string(order.get("currency"), "order.currency").upper()
    if not re.fullmatch(r"[A-Z]{3}", currency):
        fail("order.currency must be an ISO alpha-3 code")
    country = nonempty_string(order.get("country"), "order.country").upper()
    if not re.fullmatch(r"[A-Z]{2}", country):
        fail("order.country must be an ISO alpha-2 code")
    total = order.get("total_cents")
    if isinstance(total, bool) or not isinstance(total, int) or total <= 0:
        fail("order.total_cents must be a positive integer")

    checkout_session = require_provider_id(
        payment.get("checkout_session_id"), "payment.checkout_session_id", "cs_")
    payment_intent = require_provider_id(
        payment.get("payment_intent_id"), "payment.payment_intent_id", "pi_")
    payment_event = require_provider_id(
        payment.get("webhook_event_id"), "payment.webhook_event_id", "evt_")
    if payment.get("webhook_signature_verified") is not True:
        fail("Stripe webhook signature was not verified")
    if payment.get("webhook_idempotent_replay_verified") is not True:
        fail("Stripe webhook replay idempotency was not verified")
    if payment.get("order_status_after_webhook") != "paid":
        fail("order did not become paid after the verified webhook")

    service_code = require_provider_id(fulfillment.get("service_code"), "fulfillment.service_code")
    products = evidence.get("carrier_products")
    if not isinstance(products, list) or not products:
        fail("real carrier product probe returned no products")
    matched = [
        row for row in products
        if isinstance(row, dict)
        and str(row.get("code") or "").strip() == service_code
        and row.get("bound") is True
        and isinstance(row.get("countries"), list)
        and row.get("countries")
    ]
    if not matched:
        fail("selected service_code lacks bound provider country capability evidence")
    if country not in {str(code).strip().upper() for code in matched[0]["countries"]}:
        fail("order country is not covered by the probed carrier product")
    tracking_number = require_provider_id(
        fulfillment.get("tracking_number"), "fulfillment.tracking_number")
    provider_order_reference = require_provider_id(
        fulfillment.get("provider_order_reference"), "fulfillment.provider_order_reference")
    if provider_order_reference != order_no:
        fail("YunExpress provider order reference must match order number")
    if fulfillment.get("order_id") != order_id:
        fail("fulfillment is not bound to the evidence order")
    if fulfillment.get("label_ready") is not True:
        fail("provider label was not retrieved")
    if not isinstance(fulfillment.get("tracking_events"), list) or not fulfillment["tracking_events"]:
        fail("provider tracking returned no events")

    refund_id = require_provider_id(
        refund.get("provider_refund_id"), "refund.provider_refund_id", "re_")
    refund_event = require_provider_id(
        refund.get("webhook_event_id"), "refund.webhook_event_id", "evt_")
    if refund.get("payment_intent_id") != payment_intent:
        fail("refund is not bound to the paid payment intent")
    if refund.get("amount_refunded_cents") != total:
        fail("full refund evidence must equal order total")
    if refund.get("order_status_after_refund") != "refunded":
        fail("order did not become refunded")
    if refund.get("webhook_signature_verified") is not True:
        fail("refund webhook signature was not verified")

    digest = hashlib.sha256(
        json.dumps(evidence, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return {
        "order_id": order_id,
        "order_no": order_no,
        "country": country,
        "currency": currency,
        "total_cents": total,
        "checkout_session_id": checkout_session,
        "payment_intent_id": payment_intent,
        "payment_event_id": payment_event,
        "service_code": service_code,
        "tracking_number": tracking_number,
        "refund_id": refund_id,
        "refund_event_id": refund_event,
        "evidence_sha256": digest,
    }


async def stripe_get(client: httpx.AsyncClient, path: str, label: str) -> dict[str, Any]:
    try:
        response = await client.get(path)
    except httpx.HTTPError:
        fail(f"Stripe {label} re-fetch failed")
    if response.status_code != 200:
        fail(f"Stripe {label} re-fetch failed (status={response.status_code})")
    try:
        payload = response.json()
    except ValueError:
        fail(f"Stripe {label} returned invalid JSON")
    if not isinstance(payload, dict):
        fail(f"Stripe {label} returned an invalid response")
    return payload


def expect_livemode(payload: dict[str, Any], mode: str, label: str) -> None:
    expect(payload.get("livemode") is (mode == "production"),
           f"Stripe {label} livemode does not match runtime mode")


def event_object(event: dict[str, Any], label: str) -> dict[str, Any]:
    data = event.get("data")
    value = data.get("object") if isinstance(data, dict) else None
    expect(isinstance(value, dict), f"Stripe {label} event object is missing")
    assert isinstance(value, dict)
    return value


async def verify_stripe(
    facts: dict[str, Any], mode: str,
    *, transport: httpx.AsyncBaseTransport | None = None,
) -> None:
    headers = {"Stripe-Version": STRIPE_API_VERSION}
    auth = (os.environ["STRIPE_SHOP_KEY"], "")
    async with httpx.AsyncClient(
        base_url=STRIPE_API_BASE,
        headers=headers,
        auth=auth,
        timeout=20.0,
        follow_redirects=False,
        trust_env=False,
        transport=transport,
    ) as client:
        session, payment_event, refund, refund_event = await asyncio.gather(
            stripe_get(client, f"/v1/checkout/sessions/{facts['checkout_session_id']}", "checkout session"),
            stripe_get(client, f"/v1/events/{facts['payment_event_id']}", "payment event"),
            stripe_get(client, f"/v1/refunds/{facts['refund_id']}", "refund"),
            stripe_get(client, f"/v1/events/{facts['refund_event_id']}", "refund event"),
        )

    expect(session.get("id") == facts["checkout_session_id"], "Stripe checkout session ID mismatch")
    expect(session.get("mode") == "payment", "Stripe checkout session is not a one-time payment")
    expect(session.get("payment_status") == "paid", "Stripe checkout session is not paid")
    expect(session.get("payment_intent") == facts["payment_intent_id"], "Stripe payment intent mismatch")
    expect(session.get("amount_total") == facts["total_cents"], "Stripe checkout amount mismatch")
    expect(str(session.get("currency") or "").upper() == facts["currency"], "Stripe checkout currency mismatch")
    metadata = session.get("metadata")
    expect(isinstance(metadata, dict), "Stripe checkout metadata is missing")
    assert isinstance(metadata, dict)
    expect(str(metadata.get("order_no") or "") == facts["order_no"], "Stripe checkout order metadata mismatch")
    expect_livemode(session, mode, "checkout session")

    expect(payment_event.get("id") == facts["payment_event_id"], "Stripe payment event ID mismatch")
    expect(payment_event.get("type") in {
        "checkout.session.completed", "checkout.session.async_payment_succeeded",
    }, "Stripe payment event type is not a paid checkout event")
    expect_livemode(payment_event, mode, "payment event")
    paid_object = event_object(payment_event, "payment")
    expect(paid_object.get("id") == facts["checkout_session_id"], "Stripe payment event does not reference checkout")
    expect(paid_object.get("payment_intent") == facts["payment_intent_id"], "Stripe payment event intent mismatch")

    expect(refund.get("id") == facts["refund_id"], "Stripe refund ID mismatch")
    expect(refund.get("payment_intent") == facts["payment_intent_id"], "Stripe refund payment intent mismatch")
    expect(refund.get("status") == "succeeded", "Stripe refund is not succeeded")
    expect(refund.get("amount") == facts["total_cents"], "Stripe refund amount mismatch")
    expect(str(refund.get("currency") or "").upper() == facts["currency"], "Stripe refund currency mismatch")
    # Refund has no livemode field in current Stripe API versions. Its mode
    # is proven by its exact signed Charge event and the mode-bound API key.
    if "livemode" in refund:
        expect_livemode(refund, mode, "refund")

    expect(refund_event.get("id") == facts["refund_event_id"], "Stripe refund event ID mismatch")
    expect(refund_event.get("type") in {"charge.refunded", "refund.created", "refund.updated"},
           "Stripe refund event type is unsupported")
    expect_livemode(refund_event, mode, "refund event")
    refunded_object = event_object(refund_event, "refund")
    expect(refunded_object.get("payment_intent") == facts["payment_intent_id"], "Stripe refund event intent mismatch")
    if refund_event.get("type") == "charge.refunded":
        expect(bool(refund.get("charge")) and refund.get("charge") == refunded_object.get("id"),
               "Stripe refund does not belong to the signed charge")
        expect(refunded_object.get("amount_refunded") == facts["total_cents"], "Stripe refund event amount mismatch")
    else:
        expect(refunded_object.get("id") == facts["refund_id"]
               and refunded_object.get("status") == "succeeded"
               and refunded_object.get("amount") == facts["total_cents"]
               and bool(refund.get("charge"))
               and refunded_object.get("charge") == refund.get("charge")
               and str(refunded_object.get("currency") or "").upper() == facts["currency"],
               "Stripe signed refund facts mismatch")


def contains_named_value(root: Any, names: set[str], expected: str) -> bool:
    if isinstance(root, dict):
        for key, value in root.items():
            normalized = re.sub(r"[_-]", "", str(key).lower())
            if normalized in names and str(value or "").strip().upper() == expected.upper():
                return True
            if contains_named_value(value, names, expected):
                return True
    elif isinstance(root, list):
        return any(contains_named_value(value, names, expected) for value in root)
    return False


async def verify_yunexpress(
    facts: dict[str, Any],
    *, transport: httpx.AsyncBaseTransport | None = None,
) -> None:
    try:
        client = YunExpressClient(
            app_id=os.environ["YUNEXPRESS_APP_ID"],
            app_secret=os.environ["YUNEXPRESS_APP_SECRET"],
            source_key=os.environ["YUNEXPRESS_SOURCE_KEY"],
            base_url=os.environ["YUNEXPRESS_API_BASE"],
            transport=transport,
        )
    except Exception:
        fail("YunExpress verification client configuration failed")
    try:
        order_info, label, tracking, products, countries = await asyncio.gather(
            client.order_info(facts["order_no"]),
            client.label(facts["tracking_number"]),
            client.track(facts["tracking_number"]),
            client.products_for_country(facts["country"]),
            client.countries(),
        )
    except Exception:
        fail("YunExpress read-back verification failed")
    finally:
        await client.close()

    expect(str(order_info.get("waybill_number") or "") == facts["tracking_number"],
           "YunExpress order waybill mismatch")
    expect(bool(str(label.get("label") or "").strip()), "YunExpress label read-back is empty")
    events = tracking.get("events")
    expect(isinstance(events, list) and bool(events), "YunExpress tracking read-back has no events")
    expect(contains_named_value(
        products, {"code", "productcode", "servicecode", "transportationcode"}, facts["service_code"]),
        "YunExpress product read-back does not contain selected service")
    expect(contains_named_value(
        countries, {"code", "countrycode", "countryshortname", "twolettercode"}, facts["country"]),
        "YunExpress country read-back does not contain destination")


async def verify_provider_facts(
    facts: dict[str, Any], mode: str,
    *, stripe_transport: httpx.AsyncBaseTransport | None = None,
    yun_transport: httpx.AsyncBaseTransport | None = None,
) -> None:
    await verify_stripe(facts, mode, transport=stripe_transport)
    await verify_yunexpress(facts, transport=yun_transport)


async def verify_release_facts(facts: dict[str, Any], mode: str) -> None:
    # Provider objects alone do not prove our webhook handler accepted them.
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from MAPstore.scripts.commerce_delivery_receipts import read_receipts, verify_receipts
    try:
        verify_receipts(facts, await read_receipts(facts["order_id"]))
    except ValueError as exc:
        fail(str(exc))
    await verify_provider_facts(facts, mode)


def emit_success(facts: dict[str, Any], target: str, mode: str) -> None:
    print(json.dumps({
        "ok": True,
        "schema": "map.commerce-delivery-e2e.v2",
        "target": target,
        "mode": mode,
        "provider_refetched": True,
        "owner_receipts_verified": True,
        "order_id": facts["order_id"],
        "refund_id": facts["refund_id"],
        "tracking_number": facts["tracking_number"],
        "evidence_sha256": facts["evidence_sha256"],
    }, separators=(",", ":")))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("evidence", type=Path)
    args = parser.parse_args(argv)
    target, mode = validate_environment()
    facts = validate(load_evidence(args.evidence), target, mode)
    asyncio.run(verify_release_facts(facts, mode))
    emit_success(facts, target, mode)


if __name__ == "__main__":
    main()
