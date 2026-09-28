#!/usr/bin/env python3
"""Collect and reverify evidence for an already completed real test order.

This never creates a payment, parcel, or refund. Incomplete orders fail without
writing an evidence file. The output is exclusive-create and mode 0600.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from MAPstore.scripts import verify_commerce_delivery_e2e as gate
from MAPstore.scripts.commerce_delivery_receipts import ReceiptError, read_receipts, require, verify_receipts


async def collect(order_id: str, target: str, mode: str) -> dict:
    records = await read_receipts(order_id)
    orders = records.get("order", [])
    require(len(orders) == 1, "completed owner order is missing")
    order = orders[0]
    payments = [row for row in records["webhooks"] if row["event_type"] in {
        "checkout.session.completed", "checkout.session.async_payment_succeeded"}
        and row["duplicate_count"] >= 1 and row["processing_outcome"] == "processed"]
    require(bool(payments), "verified and replayed payment webhook is missing")
    payment = sorted(payments, key=lambda row: row["event_id"])[0]
    refunds = records["refunds"]
    require(len(refunds) == 1, "single full-refund receipt is required for the release test")
    refund = refunds[0]
    bookings = records["bookings"]
    require(len(bookings) == 1, "single accepted booking receipt is required for the release test")
    booking = bookings[0]
    facts = {
        "order_id": order_id, "order_no": order["order_no"],
        "currency": order["currency"], "country": order["country"],
        "total_cents": order["total_cents"],
        "checkout_session_id": order["stripe_session_id"],
        "payment_intent_id": order["payment_ref"],
        "payment_event_id": payment["event_id"],
        "refund_id": refund["provider_refund_id"],
        "refund_event_id": refund["verified_webhook_event_id"],
        "service_code": booking["service_code"], "tracking_number": booking["tracking_no"],
    }
    verify_receipts(facts, records)
    # Obtain actual tracking entries for the artifact; never invent milestones.
    async with gate.YunExpressClient.from_settings() as client:
        tracking = await client.track(facts["tracking_number"])
    evidence = {
        "schema": "map.commerce-delivery-e2e.v2", "target": target,
        "mode": mode, "mock_used": False, "result": "passed",
        "order": {"id": order_id, **{key: facts[key] for key in
                  ("order_no", "currency", "country", "total_cents")}},
        "payment": {
            "checkout_session_id": facts["checkout_session_id"],
            "payment_intent_id": facts["payment_intent_id"],
            "webhook_event_id": facts["payment_event_id"],
            "webhook_signature_verified": True,
            "webhook_idempotent_replay_verified": True,
            "order_status_after_webhook": "paid",
        },
        "carrier_products": [{"code": facts["service_code"], "bound": True,
                              "countries": [facts["country"]]}],
        "fulfillment": {
            "order_id": order_id, "provider_order_reference": facts["order_no"],
            "service_code": facts["service_code"], "tracking_number": facts["tracking_number"],
            "label_ready": True, "tracking_events": tracking.get("events", []),
        },
        "refund": {
            "provider_refund_id": facts["refund_id"],
            "payment_intent_id": facts["payment_intent_id"],
            "webhook_event_id": facts["refund_event_id"],
            "amount_refunded_cents": refund["amount_cents"],
            "order_status_after_refund": order["status"],
            "webhook_signature_verified": True,
        },
    }
    validated = gate.validate(evidence, target, mode)
    # All claims above must pass fresh provider read-back before any output.
    await gate.verify_provider_facts(validated, mode)
    return evidence


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--order-id", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    target, mode = gate.validate_environment()
    try:
        evidence = asyncio.run(collect(args.order_id, target, mode))
    except Exception as exc:
        # Provider/SQL exceptions can contain credentials or addresses.
        # Owner validation errors are deliberately fixed, secret-free text.
        gate.fail(str(exc) if isinstance(exc, ReceiptError) else "evidence collection failed")
    fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(evidence, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(json.dumps({"ok": True, "owner_receipts_verified": True,
                      "provider_refetched": True, "order_id": args.order_id}))


if __name__ == "__main__":
    main()
