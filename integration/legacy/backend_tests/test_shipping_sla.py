"""Shipping-zone SLA and free-shipping invariants."""
import pytest
from fastapi import HTTPException
from sqlalchemy import select

from thor.domain.models import PLATFORM_TENANT_SLUG, Tenant, User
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
    # Missing brokerage is intentionally distinguishable from a configured
    # zero.  Quote assembly must fail closed for the former and confirm the
    # latter; do not use a model/server default that erases that distinction.
    assert zone.brokerage_fee_cents is None
    assert ShippingZone(tenant_id="tenant", name="zero", countries=["US"],
                        brokerage_fee_cents=0).brokerage_fee_cents == 0
    assert ShippingZone(tenant_id="tenant", name="priced", countries=["US"],
                        brokerage_fee_cents=325).brokerage_fee_cents == 325
    zone.brokerage_fee_cents = None
    assert zone.brokerage_fee_cents is None

    with pytest.raises(ValueError):
        ShippingZone(tenant_id="tenant", name="bad", countries=["US"],
                     handling_business_days=-1)
    with pytest.raises(ValueError):
        ShippingZone(tenant_id="tenant", name="bad", countries=["US"],
                     brokerage_fee_cents=-1)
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


def test_shipping_zone_admin_contract_preserves_brokerage_null_and_zero():
    assert _shipping_zone_values({}) == {}
    assert _shipping_zone_values({"brokerage_fee_cents": None}) == {
        "brokerage_fee_cents": None}
    assert _shipping_zone_values({"brokerage_fee_cents": 0}) == {
        "brokerage_fee_cents": 0}
    assert _shipping_zone_values({"brokerage_fee_cents": 325}) == {
        "brokerage_fee_cents": 325}
    for invalid in (-1, True, "0"):
        with pytest.raises(HTTPException) as exc:
            _shipping_zone_values({"brokerage_fee_cents": invalid})
        assert exc.value.status_code == 422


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


async def test_shipping_zone_brokerage_admin_api_round_trip(client, db_session):
    """The platform facade preserves absent, zero, positive, and retracted rules."""
    credentials = {"email": "brokerage-admin@x.com", "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register", json={**credentials,
                                                   "tenant_name": "brokerage-admin"})
    user = await db_session.scalar(select(User).where(User.email == credentials["email"]))
    user.is_platform_admin = True
    platform = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    if platform is None:
        db_session.add(Tenant(name="平台自营", slug=PLATFORM_TENANT_SLUG,
                              plan="enterprise"))
    await db_session.commit()
    token = (await client.post("/v1/auth/login", json=credentials)).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    created = await client.post("/v1/platform/shipping-zones", headers=headers,
                                json={"name": "Brokerage zone", "countries": ["US"]})
    assert created.status_code == 200, created.text
    zone = created.json()
    assert zone["brokerage_fee_cents"] is None

    zero = await client.put(f"/v1/platform/shipping-zones/{zone['id']}",
                            headers=headers, json={"brokerage_fee_cents": 0})
    assert zero.status_code == 200 and zero.json()["brokerage_fee_cents"] == 0
    positive = await client.put(f"/v1/platform/shipping-zones/{zone['id']}",
                                headers=headers, json={"brokerage_fee_cents": 325})
    assert positive.status_code == 200 and positive.json()["brokerage_fee_cents"] == 325
    invalid = await client.put(f"/v1/platform/shipping-zones/{zone['id']}",
                               headers=headers, json={"brokerage_fee_cents": -1})
    assert invalid.status_code == 422
    retracted = await client.put(f"/v1/platform/shipping-zones/{zone['id']}",
                                 headers=headers, json={"brokerage_fee_cents": None})
    assert retracted.status_code == 200
    assert retracted.json()["brokerage_fee_cents"] is None
