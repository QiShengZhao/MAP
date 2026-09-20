"""Competitor-parity fulfillment rules: priority, tenancy and real shipping."""
import pytest
from sqlalchemy import select

from MAPstore.backend.domain.catalog_models import Product
from MAPstore.backend.domain.commerce_order_models import Order, OrderItem, Shipment
from MAPstore.backend.domain.erp_models import ErpAuditEvent
from MAPstore.services.shop_erp.fulfillment_rules import (
    matches_fulfillment_rule, normalize_conditions,
)


pytestmark = pytest.mark.asyncio


async def _register(client, email: str, tenant: str):
    reg = (await client.post("/v1/auth/register", json={
        "email": email, "password": "Str0ng!Passw0rd",
        "tenant_name": tenant})).json()
    token = (await client.post("/v1/auth/login", json={
        "email": email, "password": "Str0ng!Passw0rd"})).json()["access_token"]
    return reg, {"Authorization": f"Bearer {token}"}


async def test_rule_matcher_is_canonical_and_uses_and_semantics():
    conditions = normalize_conditions({
        "countries": ["us", "US"], "currencies": ["usd"],
        "product_ids": ["p-1"], "min_total_cents": 1000,
        "max_item_qty": 3,
    })
    assert conditions["countries"] == ["US"]
    order = {
        "currency": "USD", "total_cents": 1500,
        "address": {"country_code": "us"},
        "items": [{"product_id": "p-1", "variant_sku": "SKU-1", "qty": 2}],
    }
    assert matches_fulfillment_rule(order, conditions) is True
    assert matches_fulfillment_rule(
        {**order, "address": {"country": "CA"}}, conditions) is False
    with pytest.raises(ValueError, match="unsupported"):
        normalize_conditions({"python_expression": "True"})


async def test_rule_crud_preview_and_batch_assignment_are_tenant_scoped(
        client):
    from thor_platform import db as db_mod

    reg, headers = await _register(
        client, "fulfillment-rules@x.com", "fulfillment-rules")
    tenant_id = reg["tenant_id"]
    _, foreign_headers = await _register(
        client, "fulfillment-rules-other@x.com", "fulfillment-rules-other")

    carrier_response = await client.post(
        "/v1/erp/carriers", headers=headers,
        json={"code": "RULE-CARRIER", "name": "Rule carrier"})
    assert carrier_response.status_code == 200, carrier_response.text
    carrier_id = carrier_response.json()["id"]
    primary_response = await client.post(
        "/v1/erp/carriers", headers=headers,
        json={"code": "RULE-PRIMARY", "name": "Primary carrier",
              "config": '{"countries":["CA"]}'})
    assert primary_response.status_code == 200, primary_response.text
    primary_carrier_id = primary_response.json()["id"]
    assert (await client.post(
        "/v1/erp/warehouses", headers=headers,
        json={"name": "US rule warehouse", "code": "US-RULE",
              "region": "US"})).status_code == 200
    warehouses = (await client.get(
        "/v1/erp/warehouses", headers=headers)).json()["warehouses"]
    warehouse_id = next(row["id"] for row in warehouses
                        if row["code"] == "US-RULE")

    invalid = await client.post(
        "/v1/erp/fulfillment/rules", headers=headers,
        json={"name": "Unsafe", "conditions": {"expression": "1 == 1"},
              "carrier_id": carrier_id})
    assert invalid.status_code == 422
    foreign_ref = await client.post(
        "/v1/erp/fulfillment/rules", headers=foreign_headers,
        json={"name": "Foreign ref", "carrier_id": carrier_id})
    assert foreign_ref.status_code == 422

    created = await client.post(
        "/v1/erp/fulfillment/rules", headers=headers,
        json={
            "name": "US orders", "priority": 10,
            "conditions": {"countries": ["us"], "min_total_cents": 1000},
            "carrier_id": primary_carrier_id,
            "fallback_carrier_ids": [carrier_id],
            "warehouse_id": warehouse_id,
        })
    assert created.status_code == 200, created.text
    rule = created.json()["rule"]
    assert rule["conditions"] == {
        "countries": ["US"], "min_total_cents": 1000}
    assert rule["fallback_carrier_ids"] == [carrier_id]
    assert (await client.get(
        "/v1/erp/fulfillment/rules", headers=foreign_headers)).json() == {
            "rules": []}

    async with db_mod.SessionLocal() as db:
        product = Product(
            tenant_id=tenant_id, name="Rule product", price_cents=1600,
            stock=5, active=True, category_id="c1")
        db.add(product)
        await db.flush()
        order = Order(
            tenant_id=tenant_id, seller_tenant_id=tenant_id,
            user_id=reg["user_id"], order_no="SHOP-RULE-001", status="paid",
            currency="USD", subtotal_cents=1600, total_cents=1600,
            address={"country": "US", "city": "New York"})
        db.add(order)
        await db.flush()
        db.add(OrderItem(
            tenant_id=tenant_id, order_id=order.id, product_id=product.id,
            product_name=product.name, unit_price_cents=1600, qty=1))
        await db.commit()
        order_id = order.id

    preview = await client.post(
        "/v1/erp/fulfillment/rules/preview", headers=headers,
        json={"order_id": order_id})
    assert preview.status_code == 200, preview.text
    assert preview.json()["rule"]["id"] == rule["id"]
    assert preview.json()["carrier_selection"]["selected_carrier_id"] == carrier_id
    assert preview.json()["carrier_selection"]["fallback_used"] is True

    batch_response = await client.post(
        "/v1/erp/fulfillment/batches", headers=headers,
        json={"order_ids": [order_id]})
    assert batch_response.status_code == 200, batch_response.text
    batch_id = batch_response.json()["id"]
    detail = (await client.get(
        f"/v1/erp/fulfillment/batches/{batch_id}", headers=headers)).json()
    # The primary carrier only serves CA, so the US order uses the configured
    # secondary channel. This is a real routing fallback, not a fake label.
    assert detail["orders"][0]["carrier"] == carrier_id
    assert detail["orders"][0]["routing_rule_id"] == rule["id"]
    assert detail["orders"][0]["warehouse_id"] == warehouse_id

    shipped = await client.post(
        f"/v1/erp/fulfillment/batches/{batch_id}/ship", headers=headers,
        json={"tracking": {order_id: "RULE-TRACK-001"}})
    assert shipped.status_code == 200, shipped.text
    async with db_mod.SessionLocal() as db:
        shipment = await db.scalar(select(Shipment).where(
            Shipment.order_id == order_id))
        assert shipment is not None
        assert shipment.warehouse_id == warehouse_id
        audit = await db.scalar(select(ErpAuditEvent).where(
            ErpAuditEvent.tenant_id == tenant_id,
            ErpAuditEvent.action == "fulfillment_batch.created"))
        assert audit.after_json["rule_assignments"][0]["rule_id"] == rule["id"]
        assert audit.after_json["rule_assignments"][0]["fallback_used"] is True

    updated = await client.patch(
        f"/v1/erp/fulfillment/rules/{rule['id']}", headers=headers,
        json={"enabled": False})
    assert updated.status_code == 200
    assert updated.json()["rule"]["enabled"] is False
    assert (await client.delete(
        f"/v1/erp/fulfillment/rules/{rule['id']}",
        headers=headers)).status_code == 200
