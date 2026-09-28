"""Focused checks for buyer-facing multi-package transaction status."""

from MAPstore.services.shop_order.transaction_status import summarize_fulfillment


def test_no_package_is_not_presented_as_a_delivery():
    assert summarize_fulfillment([]) == {
        "status": "not_shipped",
        "shipment_count": 0,
        "delivered_shipment_count": 0,
        "active_shipment_count": 0,
    }


def test_partial_delivery_remains_visible_with_multiple_packages():
    summary = summarize_fulfillment([
        {"status": "delivered"},
        {"status": "in_transit"},
        {"status": "preparing"},
    ])
    assert summary == {
        "status": "partially_delivered",
        "shipment_count": 3,
        "delivered_shipment_count": 1,
        "active_shipment_count": 1,
    }


def test_all_delivered_requires_every_package_to_be_delivered():
    summary = summarize_fulfillment([
        {"status": "delivered"},
        {"status": "delivered"},
    ])
    assert summary["status"] == "delivered"
    assert summary["delivered_shipment_count"] == 2
