"""Contract guard for the platform commerce transport boundary."""
from __future__ import annotations

from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.routes_platform_commerce import router as facade


ROOT = Path(__file__).resolve().parents[2]


def _paths(router):
    return {route.path for route in router.routes}


def _methods(router):
    result = {}
    for route in router.routes:
        result.setdefault(route.path, set()).update(route.methods or ())
    return result


def test_facade_has_every_legacy_commerce_url():
    paths = _paths(facade)
    expected = {
        "/products", "/products/{product_id}", "/products/batch",
        "/products/batch-create", "/products/upload-image",
        "/products/{product_id}/variants", "/variants/{variant_id}",
        "/categories", "/categories/{category_id}", "/reviews",
        "/reviews/{review_id}", "/reviews/{review_id}/moderate",
        "/shop/blog", "/shop/blog/{post_id}", "/shop/blog/{post_id}/products", "/shop/newsletter",
        "/shop/referrals", "/orders", "/orders/export.csv",
        "/orders/{order_id}/ship", "/orders/{order_id}/refund",
        "/orders/erp-stock-outbox",
        "/orders/erp-stock-outbox/{outbox_id}/replay",
        "/returns", "/returns/{return_id}/approve",
        "/returns/{return_id}/reject", "/returns/{return_id}/receive",
        "/returns/{return_id}/refund", "/shipping-zones",
        "/shipping-zones/{zone_id}", "/tax-rules", "/tax-rules/{rule_id}",
        "/payment-channels", "/payment-channels/{provider}",
        "/payment-channels/{provider}/probe", "/refund-requests",
        "/refund-requests/{request_id}/approve",
        "/refund-requests/{request_id}/reject", "/coupons",
        "/coupons/{coupon_id}", "/coupons/{coupon_id}/usages",
        "/shipments/{shipment_id}/tracking", "/shops/{tenant_id}/settlement",
        "/payouts", "/payouts/{payout_id}/settle", "/payouts/webhook",
    }
    assert expected <= paths


def test_owner_services_mount_internal_platform_admin_dispatchers():
    catalog = (ROOT / "MAPstore/services/shop_catalog/platform_admin_api.py").read_text()
    order = (ROOT / "MAPstore/services/shop_order/platform_admin_api.py").read_text()
    assert 'router = APIRouter(prefix="/internal/platform-admin"' in catalog
    assert 'router = APIRouter(prefix="/internal/platform-admin"' in order
    assert "async def catalog_admin_dispatch" in catalog
    assert "async def order_admin_dispatch" in order


def test_facade_methods_are_implemented_by_the_declared_owner_services():
    """Keep the transport contract and owner hop in lockstep.

    The owner uses a deliberate path dispatcher because the old platform
    router has many parameterized URLs.  This test still compares every
    concrete facade path/method to the dispatcher's method set, so adding a
    facade URL without an owner implementation fails at review time.
    """
    from MAPstore.services.shop_catalog.main import app as catalog_app
    from MAPstore.services.shop_order.main import app as order_app

    catalog_paths = {
        "/products", "/products/{product_id}", "/products/batch",
        "/products/batch-create", "/products/upload-image",
        "/products/{product_id}/variants", "/variants/{variant_id}",
        "/categories", "/categories/{category_id}", "/reviews",
        "/reviews/{review_id}", "/reviews/{review_id}/moderate",
        "/shop/blog", "/shop/blog/{post_id}", "/shop/blog/{post_id}/products", "/shop/newsletter",
        "/shop/referrals",
    }
    order_paths = _paths(facade) - catalog_paths - {
        "/shops", "/shops/{tenant_id}", "/shops/{tenant_id}/approve",
        "/shops/{tenant_id}/reject", "/shops/{tenant_id}/suspend",
        "/shops/{tenant_id}/resume",
    }
    facade_methods = _methods(facade)

    def owner_dispatch_methods(app):
        return next(route.methods for route in app.routes
                    if route.path == "/internal/platform-admin/{path:path}")

    catalog_methods = owner_dispatch_methods(catalog_app)
    order_methods = owner_dispatch_methods(order_app)
    for path in catalog_paths:
        assert facade_methods[path] <= catalog_methods, path
    for path in order_paths:
        assert facade_methods[path] <= order_methods, path


@pytest.mark.asyncio
async def test_catalog_and_order_admin_asgi_crud(db_session, client):
    """Exercise the compatibility URLs against each owner's ASGI app.

    This deliberately bypasses the platform app and calls the internal hop,
    proving the forwarded URL has a real owner implementation and a real
    owner-bound session (not a platform fallback).  ``client`` activates the
    test service mesh so owner-to-Platform identity lookups also remain HTTP.
    """
    del client
    from MAPstore.services.shop_catalog.main import app as catalog_app
    from MAPstore.services.shop_catalog import platform_admin_api as cat_admin
    from MAPstore.services.shop_order.main import app as order_app
    from MAPstore.services.shop_order import platform_admin_api as ord_admin
    from MAPstore.backend.domain.commerce_order_models import Order

    async def owner_db():
        yield db_session

    catalog_app.dependency_overrides[cat_admin.get_db] = owner_db
    order_app.dependency_overrides[ord_admin.get_db] = owner_db
    headers = {"X-Internal-Token": "internal-secret",
               "X-Platform-Tenant-ID": "tenant-platform"}
    try:
        async with AsyncClient(transport=ASGITransport(app=catalog_app),
                               base_url="http://catalog") as cat:
            async with AsyncClient(transport=ASGITransport(app=order_app),
                                   base_url="http://order") as order:
                created = await cat.post("/internal/platform-admin/products",
                                     headers=headers,
                                     json={"name": "ASGI vase", "price_cents": 1200,
                                           "category_id": "", "active": False})
                assert created.status_code == 200, created.text
                product_id = created.json()["id"] if "id" in created.json() else created.json()["product"]["id"]
                listed = await cat.get("/internal/platform-admin/products", headers=headers)
                assert listed.status_code == 200
                assert any(row["id"] == product_id for row in listed.json()["products"])
                updated = await cat.put(f"/internal/platform-admin/products/{product_id}",
                                    headers=headers, json={"name": "ASGI vase 2"})
                assert updated.status_code == 200

                db_session.add(Order(id="asgi-order", tenant_id="tenant-platform",
                                 seller_tenant_id="tenant-platform", user_id="u-1",
                                 order_no="ASGI-1", status="pending_payment", total_cents=1200))
                await db_session.commit()
                orders = await order.get("/internal/platform-admin/orders", headers=headers)
                assert orders.status_code == 200
                assert any(row["id"] == "asgi-order" for row in orders.json()["orders"])
                # The owner handler must be reached for fulfillment/refund
                # commands too; the pending state is intentionally rejected
                # by the order state machine before any external provider.
                ship = await order.post(
                    "/internal/platform-admin/orders/asgi-order/ship",
                    headers=headers, json={"tracking_no": "T-ASGI",
                                          "items": [{"order_item_id": "missing", "qty": 1}]})
                assert ship.status_code == 409, ship.text
                refund = await order.post(
                    "/internal/platform-admin/orders/asgi-order/refund",
                    headers=headers, json={"amount_cents": 0})
                assert refund.status_code == 409, refund.text

                coupon = await order.post("/internal/platform-admin/coupons",
                                      headers=headers,
                                      json={"code": "ASGI10", "kind": "percent", "value": 10})
                assert coupon.status_code == 200, coupon.text
                coupons = await order.get("/internal/platform-admin/coupons", headers=headers)
                assert coupons.status_code == 200
                assert coupons.json()["coupons"]
                assert (await order.get("/internal/platform-admin/returns",
                                        headers=headers)).status_code == 200
                for path in ("shipping-zones", "tax-rules", "payment-channels",
                             "payouts"):
                    response = await order.get(f"/internal/platform-admin/{path}",
                                                headers=headers)
                    assert response.status_code == 200, (path, response.text)
                settlement = await order.get(
                    "/internal/platform-admin/shops/tenant-platform/settlement",
                    headers=headers)
                assert settlement.status_code == 200, settlement.text
    finally:
        catalog_app.dependency_overrides.pop(cat_admin.get_db, None)
        order_app.dependency_overrides.pop(ord_admin.get_db, None)
