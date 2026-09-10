"""Shipping-zone SLA and free-shipping invariants."""
import pytest
from fastapi import HTTPException

from MAPstore.backend.domain.commerce_order_models import ShippingZone
from MAPstore.services.shop_order.api import _quote_fee
from MAPstore.services.shop_order.platform_admin_api import _shipping_zone_values


def test_shipping_zone_defaults_are_safe_and_sla_is_validated():
    zone = ShippingZone(tenant_id="tenant", name="US", countries=["US"])
    assert zone.handling_business_days == 0
    assert zone.transit_min_business_days == 0
    assert zone.transit_max_business_days == 0
    assert zone.free_shipping_threshold_cents == 0
    assert zone.free_shipping_max_weight_g == 0

    with pytest.raises(ValueError):
        ShippingZone(tenant_id="tenant", name="bad", countries=["US"],
                     handling_business_days=-1)
    with pytest.raises(ValueError):
        ShippingZone(tenant_id="tenant", name="bad", countries=["US"],
                     transit_min_business_days=3, transit_max_business_days=2)


def test_free_shipping_requires_threshold_and_weight_limit():
    zone = ShippingZone(
        tenant_id="tenant", name="US", countries=["US"],
        base_fee_cents=1499, per_kg_fee_cents=600,
        free_weight_g=500, free_shipping_threshold_cents=12500,
        free_shipping_max_weight_g=2000)
    assert _quote_fee(zone, 1, 1500, 12500) == 0
    assert _quote_fee(zone, 1, 2500, 12500) > 0
    assert _quote_fee(zone, 1, 1500, 12499) > 0


def test_shipping_zone_admin_contract_normalizes_market_codes():
    values = _shipping_zone_values({
        "name": "  United States · Tracked Standard  ",
        "countries": ["us", "US"],
        "currency": "usd",
        "warehouse": "  Platform cross-border fulfillment  ",
    })
    assert values["name"] == "United States · Tracked Standard"
    assert values["countries"] == ["US"]
    assert values["currency"] == "USD"
    assert values["warehouse"] == "Platform cross-border fulfillment"


def test_shipping_zone_partial_sla_update_defers_range_check_to_existing_row():
    # A PUT may update just one side of the range.  The CRUD handler combines
    # it with the persisted value before comparing the final pair.
    assert _shipping_zone_values({
        "transit_min_business_days": 11,
    }) == {"transit_min_business_days": 11}
    with pytest.raises(HTTPException) as exc:
        _shipping_zone_values({
            "transit_min_business_days": 20,
            "transit_max_business_days": 11,
        })
    assert getattr(exc.value, "status_code", None) == 422
