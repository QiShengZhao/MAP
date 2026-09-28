"""P1 public Merchant API contract, scope, and service-boundary tests."""

from datetime import datetime

import pytest

from MAPstore.backend.domain.catalog_models import Product
from MAPstore.backend.domain.commerce_order_models import Order
from MAPstore.backend.domain.d4_openapi_models import MerchantApiKey
from MAPstore.services.shop_erp.openapi import (
    _SCOPES, _hash_key, _mask, new_api_key_plain,
)


pytestmark = pytest.mark.asyncio
TENANT = "merchant-contract-tenant"
FOREIGN_TENANT = "merchant-contract-foreign"


def _key(tenant_id: str, plain: str, scopes: list[str]) -> MerchantApiKey:
    return MerchantApiKey(
        tenant_id=tenant_id, name=f"key-{tenant_id}",
        key_hash=_hash_key(plain), key_prefix=plain[:8],
        secret_masked=_mask(plain), scopes=scopes)


async def test_metadata_and_scope_allowlist_are_stable(client):
    from MAPstore.services.shop_erp.merchant_api import PUBLIC_API_VERSION

    response = await client.get("/v1/merchant")
    assert response.status_code == 200
    assert response.json()["api_version"] == PUBLIC_API_VERSION == "v1"
    assert set(response.json()["scopes"]) == set(_SCOPES)
    assert "order.write" not in response.json()["scopes"]
    assert "customer.read" not in response.json()["scopes"]


async def test_withdrawn_stored_scopes_fail_closed(client, db_session):
    plain = new_api_key_plain()
    db_session.add(_key(TENANT, plain, ["order.write", "customer.read"]))
    await db_session.commit()

    response = await client.get(
        "/v1/merchant/orders", headers={"Authorization": f"Bearer {plain}"})
    assert response.status_code == 403
    # The key-management representation must not advertise withdrawn scopes.
    from MAPstore.services.shop_erp.openapi import _public
    stored = _key(TENANT, plain, ["order.write", "customer.read"])
    stored.created_at = datetime.utcnow()
    assert _public(stored)["scopes"] == []


async def test_order_read_is_tenant_scoped_and_paginated(client, db_session):
    plain = new_api_key_plain()
    orders = [
        Order(tenant_id=f"buyer-{i}", seller_tenant_id=TENANT,
              user_id=f"buyer-{i}", order_no=f"SHOP-CONTRACT-{i}",
              status="paid", currency="USD", total_cents=100 + i)
        for i in range(2)
    ]
    foreign = Order(tenant_id="buyer-foreign", seller_tenant_id=FOREIGN_TENANT,
                    user_id="buyer-foreign", order_no="SHOP-CONTRACT-X",
                    status="paid", currency="USD", total_cents=999)
    db_session.add_all([_key(TENANT, plain, ["order.read"]), *orders, foreign])
    await db_session.commit()

    response = await client.get(
        "/v1/merchant/orders?page=2&page_size=1",
        headers={"Authorization": f"Bearer {plain}"})
    assert response.status_code == 200, response.text
    payload = response.json()
    assert len(payload["orders"]) == 1
    assert payload["pagination"] == {
        "page": 2, "page_size": 1, "total": 2, "has_more": False}
    assert "tenant_id" not in payload["orders"][0]
    assert "seller_tenant_id" not in payload["orders"][0]
    assert "is_test" not in payload["orders"][0]
    assert "SHOP-CONTRACT-X" not in {
        row["order_no"] for row in payload["orders"]}

    foreign_detail = await client.get(
        f"/v1/merchant/orders/{foreign.id}",
        headers={"Authorization": f"Bearer {plain}"})
    assert foreign_detail.status_code == 404


async def test_inventory_read_uses_catalog_scope_and_page_limit(client, db_session):
    plain = new_api_key_plain()
    products = [
        Product(tenant_id=TENANT, name=f"Inventory {i}", stock=i + 1,
                reserved_stock=0, active=True)
        for i in range(2)
    ]
    foreign = Product(tenant_id=FOREIGN_TENANT, name="Foreign inventory",
                      stock=99, active=True)
    db_session.add_all([_key(TENANT, plain, ["inventory.read"]),
                        *products, foreign])
    await db_session.commit()

    response = await client.get(
        "/v1/merchant/inventory?page=1&page_size=1",
        headers={"Authorization": f"Bearer {plain}"})
    assert response.status_code == 200, response.text
    payload = response.json()
    assert len(payload["inventory"]) == 1
    assert payload["pagination"]["total"] == 2
    assert payload["inventory"][0]["product_id"] in {p.id for p in products}
    assert all(item["product_id"] != foreign.id
               for item in payload["inventory"])


async def test_product_detail_serializes_namespace_without_internal_fields(
        client, db_session):
    plain = new_api_key_plain()
    product = Product(tenant_id=TENANT, name="DTO product", price_cents=123,
                      stock=4, active=True, payment_provider="stripe",
                      waffo_product_id="internal-waffo-id")
    db_session.add_all([_key(TENANT, plain, ["product.read"]), product])
    await db_session.commit()

    response = await client.get(
        f"/v1/merchant/products/{product.id}",
        headers={"Authorization": f"Bearer {plain}"})
    assert response.status_code == 200, response.text
    public = response.json()["product"]
    assert public["id"] == product.id
    assert public["name"] == "DTO product"
    assert "tenant_id" not in public
    assert "payment_provider" not in public
    assert "waffo_product_id" not in public


async def test_product_list_pages_after_authoritative_active_filter(
        client, db_session):
    plain = new_api_key_plain()
    active = [Product(tenant_id=TENANT, name=f"Active {i}", active=True)
              for i in range(2)]
    inactive = Product(tenant_id=TENANT, name="Inactive", active=False)
    db_session.add_all([_key(TENANT, plain, ["product.read"]),
                        *active, inactive])
    await db_session.commit()

    response = await client.get(
        "/v1/merchant/products?page=2&page_size=1",
        headers={"Authorization": f"Bearer {plain}"})
    assert response.status_code == 200, response.text
    payload = response.json()
    assert len(payload["products"]) == 1
    assert payload["pagination"] == {
        "page": 2, "page_size": 1, "total": 2, "has_more": False}
    assert payload["products"][0]["active"] is True


async def test_order_scope_is_required_for_order_read(client, db_session):
    plain = new_api_key_plain()
    db_session.add(_key(TENANT, plain, ["product.read"]))
    await db_session.commit()
    response = await client.get(
        "/v1/merchant/orders", headers={"Authorization": f"Bearer {plain}"})
    assert response.status_code == 403
