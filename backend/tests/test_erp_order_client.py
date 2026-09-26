"""Contract tests for the ERP -> shop-order boundary client."""
import httpx
import json
import pytest
import ast
from pathlib import Path
from fastapi import HTTPException

from thor_platform.config import settings
from thor.platform.infra import service_client
from MAPstore.backend.domain.commerce_order_models import Order, Shipment
from MAPstore.services.shop_erp.order_client import ErpOrderClient


async def test_remote_client_sends_auth_and_stable_query(monkeypatch):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["token"] = request.headers.get("X-Internal-Token")
        return httpx.Response(200, json={"orders": [{"id": "o-1"}]})

    real = httpx.AsyncClient

    def factory(**kwargs):
        return real(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(service_client.httpx, "AsyncClient", factory)
    monkeypatch.setattr(settings, "ORDER_SERVICE_URL", "http://order-svc")
    client = ErpOrderClient()
    result = await client.tenant_orders("seller-1", status="paid", limit=7)

    assert result == [{"id": "o-1"}]
    assert seen["token"] == settings.INTERNAL_TOKEN
    assert seen["url"] == "http://order-svc/internal/orders/tenant-orders?tenant_id=seller-1&limit=7&status=paid"


async def test_remote_page_client_uses_order_erp_page_contract(monkeypatch):
    """Workbench pagination must use the richer, real Order ERP RPC.

    The old ``merchant-orders`` projection omits ``user_id`` and encouraged
    ERP to fetch a prefix then filter it locally.  This contract locks the
    page client to the Order-owned total/offset envelope instead.
    """
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return httpx.Response(200, json={
            "orders": [{"id": "o-201", "user_id": "buyer-1"}],
            "offset": 200, "limit": 100, "total": 301,
            "has_more": True,
        })

    real = httpx.AsyncClient

    def factory(**kwargs):
        return real(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(service_client.httpx, "AsyncClient", factory)
    monkeypatch.setattr(settings, "ORDER_SERVICE_URL", "http://order-svc")
    result = await ErpOrderClient().tenant_orders_page(
        "seller-1", status="paid", limit=100, offset=200)

    assert result["total"] == 301
    assert result["orders"][0]["user_id"] == "buyer-1"
    assert seen["url"] == (
        "http://order-svc/internal/orders/tenant-orders?tenant_id=seller-1&limit=100&offset=200&status=paid")


async def test_remote_client_maps_upstream_failures(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, json={"detail": "order down"})

    real = httpx.AsyncClient

    def factory(**kwargs):
        return real(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(service_client.httpx, "AsyncClient", factory)
    monkeypatch.setattr(settings, "ORDER_SERVICE_URL", "http://order-svc")
    with pytest.raises(HTTPException) as exc:
        await ErpOrderClient().order_stats("seller-1")
    assert exc.value.status_code == 503


async def test_missing_order_service_url_fails_closed(monkeypatch):
    monkeypatch.setattr(settings, "ORDER_SERVICE_URL", "")
    with pytest.raises(HTTPException) as exc:
        await ErpOrderClient().tenant_orders(
            "seller-1", status="paid", limit=3, db="ignored-session")
    assert exc.value.status_code == 503
    assert exc.value.detail == "ORDER_SERVICE_URL is required"


async def test_order_owner_returns_all_shipment_facts_to_erp(db_session):
    """The workbench list/detail needs real parcels, not a UI-only field."""
    from MAPstore.services.shop_order.erp_internal_api import (
        order_detail, tenant_orders)

    order = Order(tenant_id="buyer-1", seller_tenant_id="seller-1",
                  user_id="buyer-1",
                  order_no="SHOP-ERP-PARCELS", status="shipped",
                  total_cents=1200, currency="USD")
    db_session.add(order)
    await db_session.flush()
    db_session.add_all([
        Shipment(tenant_id="buyer-1", order_id=order.id, carrier="yunexpress",
                 tracking_no="YT-ERP-1", status="shipped"),
        Shipment(tenant_id="buyer-1", order_id=order.id, carrier="yunexpress",
                 tracking_no="YT-ERP-2", status="delivered"),
    ])
    await db_session.commit()

    detail = await order_detail(order.id, tenant_id="seller-1", db=db_session)
    assert {row["tracking_no"] for row in detail["shipments"]} == {
        "YT-ERP-1", "YT-ERP-2"}
    page = await tenant_orders(tenant_id="seller-1", limit=50, offset=0,
                               db=db_session)
    listed = next(row for row in page["orders"] if row["id"] == order.id)
    assert {row["tracking_no"] for row in listed["shipments"]} == {
        "YT-ERP-1", "YT-ERP-2"}


async def test_remote_order_operations_use_order_rpc_boundary(monkeypatch):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path,
                     dict(request.url.params), request.read().decode()))
        return httpx.Response(200, json={"ok": True, "child_order_id": "child-1",
                                         "order_id": "order-1",
                                         "order_item_id": "item-1"})

    real = httpx.AsyncClient

    def factory(**kwargs):
        return real(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(service_client.httpx, "AsyncClient", factory)
    monkeypatch.setattr(settings, "ORDER_SERVICE_URL", "http://order-svc")
    client = ErpOrderClient()
    await client.split_order("tenant-1", "order-1", "item-1", 2,
                             reason="split", actor_id="user-1")
    await client.merge_orders("tenant-1", ["order-1", "order-2"],
                              reason="merge", actor_id="user-1")
    await client.change_address("tenant-1", "order-1", {"city": "Shenzhen"},
                                reason="address", actor_id="user-1")
    await client.replace_item("tenant-1", "order-1", "item-1", "product-2",
                              reason="replace", actor_id="user-1")
    await client.reship("tenant-1", "order-1", "item-1", 1,
                        reason="reship", actor_id="user-1")

    assert [row[:3] for row in seen] == [
        ("POST", "/internal/orders/order-1/split",
         {"tenant_id": "tenant-1", "actor_id": "user-1", "actor_kind": "user"}),
        ("POST", "/internal/orders/merge",
         {"tenant_id": "tenant-1", "actor_id": "user-1", "actor_kind": "user"}),
        ("PATCH", "/internal/orders/order-1/address",
         {"tenant_id": "tenant-1", "actor_id": "user-1", "actor_kind": "user"}),
        ("PATCH", "/internal/orders/order-1/items/item-1",
         {"tenant_id": "tenant-1", "actor_id": "user-1", "actor_kind": "user"}),
        ("POST", "/internal/orders/order-1/reship",
         {"tenant_id": "tenant-1", "actor_id": "user-1", "actor_kind": "user"}),
    ]


async def test_remote_refund_approval_uses_order_money_authority(monkeypatch):
    """ERP may approve refunds only through Order's provider-aware RPC."""
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["params"] = dict(request.url.params)
        seen["body"] = request.read().decode()
        return httpx.Response(200, json={"ok": True, "status": "approved",
                                         "refund_id": "re_1"})

    real = httpx.AsyncClient
    monkeypatch.setattr(
        service_client.httpx, "AsyncClient",
        lambda **kwargs: real(transport=httpx.MockTransport(handler), **kwargs))
    monkeypatch.setattr(settings, "ORDER_SERVICE_URL", "http://order-svc")

    result = await ErpOrderClient().approve_refund(
        "request-1", "seller-1", actor_id="erp-admin",
        decision_reason="买家符合退款政策", operation_key="erp-refund-request-1")

    assert result["refund_id"] == "re_1"
    assert seen["method"] == "POST"
    assert seen["path"] == "/internal/orders/refund-requests/request-1/approve"
    assert seen["params"] == {"tenant_id": "seller-1"}
    assert json.loads(seen["body"]) == {
        "actor_id": "erp-admin",
        "decision_reason": "买家符合退款政策",
        "operation_key": "erp-refund-request-1",
    }


async def test_direct_refund_rpc_signs_erp_actor_and_amount(monkeypatch):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["headers"] = request.headers
        seen["body"] = request.read().decode()
        return httpx.Response(200, json={"ok": True})

    real = httpx.AsyncClient
    monkeypatch.setattr(service_client.httpx, "AsyncClient",
                        lambda **kwargs: real(transport=httpx.MockTransport(handler), **kwargs))
    monkeypatch.setattr(settings, "ORDER_SERVICE_URL", "http://order-svc")
    result = await ErpOrderClient().refund_order(
        "order-1", "seller-1", 123, actor_id="erp-operator-1")

    assert result == {"ok": True}
    assert seen["path"] == "/internal/orders/order-1/refund"
    assert seen["headers"]["X-Internal-Operator"] == "erp-operator-1"
    assert seen["headers"]["X-Internal-Tenant"] == "seller-1"
    assert seen["headers"]["X-Internal-Amount-Cents"] == "123"
    assert json.loads(seen["body"]) == {"amount_cents": 123}


async def test_remote_apac_configuration_uses_order_dtos(monkeypatch):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path,
                     dict(request.url.params), request.read().decode()))
        if request.url.path.endswith("payment-methods/availability"):
            return httpx.Response(200, json={"methods": [{
                "code": "card", "available": True,
                "availability": "routable"}]})
        if request.url.path.endswith("payment-methods"):
            return httpx.Response(200, json={"methods": [{"code": "paynow"}]})
        return httpx.Response(200, json={"rules": [{"country": "SG",
                                                     "rate_bps": 900}]})

    real = httpx.AsyncClient

    def factory(**kwargs):
        return real(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(service_client.httpx, "AsyncClient", factory)
    monkeypatch.setattr(settings, "ORDER_SERVICE_URL", "http://order-svc")
    client = ErpOrderClient()
    await client.upsert_payment_method("tenant-1", {"code": "paynow"})
    assert await client.list_payment_methods("tenant-1", country="SG") == [
        {"code": "paynow"}]
    assert await client.payment_method_availability(
        "tenant-1", country="SG", currency="SGD") == [{
            "code": "card", "available": True, "availability": "routable"}]
    await client.upsert_tax_rule("tenant-1", {
        "country": "SG", "regime": "sg_gst", "rate_bps": 900})
    assert await client.list_tax_rules("tenant-1", country="SG") == [{
        "country": "SG", "rate_bps": 900}]
    assert [row[:3] for row in seen] == [
        ("PUT", "/internal/orders/payment-methods", {"tenant_id": "tenant-1"}),
        ("GET", "/internal/orders/payment-methods", {
            "tenant_id": "tenant-1", "country": "SG", "currency": "",
        }),
        ("GET", "/internal/orders/payment-methods/availability", {
            "tenant_id": "tenant-1", "country": "SG", "currency": "SGD",
        }),
        ("PUT", "/internal/orders/tax-rules", {"tenant_id": "tenant-1"}),
        ("GET", "/internal/orders/tax-rules", {
            "tenant_id": "tenant-1", "country": "SG", "regime": ""}),
    ]


def test_order_operations_rpc_routes_and_erp_boundary():
    from MAPstore.services.shop_order import erp_internal_api

    paths = {route.path for route in erp_internal_api.router.routes}
    assert {
        "/internal/orders/{order_id}/split",
        "/internal/orders/merge",
        "/internal/orders/{order_id}/address",
        "/internal/orders/{order_id}/items/{order_item_id}",
        "/internal/orders/{order_id}/reship",
    } <= paths

    path = (Path(__file__).resolve().parents[2] /
            "MAPstore/services/shop_erp/order_operations_api.py")
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imports = [node.module for node in ast.walk(tree)
               if isinstance(node, ast.ImportFrom) and node.module]
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    assert "MAPstore.services.shop_order.order_operations" not in imports
    assert "thor.domain.models" not in imports
    assert "MAPstore.services.shop_order" not in path.read_text(encoding="utf-8")
    assert "session_for" not in names
    # The facade never binds or passes a local domain session to Order code.
    assert "ERP" not in {node.id for node in ast.walk(tree)
                         if isinstance(node, ast.Name)}


def test_erp_order_client_has_no_local_implementation_fallback():
    path = (Path(__file__).resolve().parents[2] /
            "MAPstore/services/shop_erp/order_client.py")
    tree = ast.parse(path.read_text(encoding="utf-8"))
    modules = {
        node.module for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module
    }
    assert not any(module.startswith("MAPstore.services.shop_order")
                   for module in modules)
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    assert "_local" not in names


def test_erp_apac_payment_tax_use_order_client_not_order_orm():
    path = (Path(__file__).resolve().parents[2] /
            "MAPstore/services/shop_erp/apac_market.py")
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imported = {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        and node.module == "MAPstore.backend.domain.e4_apac"
        for alias in node.names
    }
    assert "PaymentMethod" not in imported
    assert "ApacTaxRule" not in imported
    names = {node.id for node in ast.walk(tree)
             if isinstance(node, ast.Name)}
    assert "ErpOrderClient" in names


@pytest.mark.parametrize("path", [
    "/internal/orders/tenant-orders",
    "/internal/orders/stats",
    "/internal/orders/sales",
    "/internal/orders/shipments",
    "/internal/orders/refund-requests",
    "/internal/orders/coupons",
    "/internal/orders/settlement/ledger",
    "/internal/orders/settlement/summary",
    "/internal/orders/payouts",
    "/internal/orders/payment-methods",
    "/internal/orders/payment-methods/availability",
    "/internal/orders/tax-rules",
])
async def test_static_erp_order_routes_are_reached_by_asgi(client, path):
    """Static collection paths must not be captured by an order-id route."""
    from httpx import ASGITransport, AsyncClient
    from MAPstore.services.shop_order.main import app as order_app

    # The shop-order process owns these routes; the platform aggregate app is a
    # different process in split deployment and intentionally does not mount it.
    async with AsyncClient(transport=ASGITransport(app=order_app),
                           base_url="http://order") as order_client:
        response = await order_client.get(
            path, headers={"X-Internal-Token": settings.INTERNAL_TOKEN})
    # Missing tenant_id is validated by the selected endpoint. A 404 here would
    # mean the path was not registered or was captured by a wrong app/router.
    assert response.status_code == 422, (path, response.text)


async def test_dynamic_order_detail_route_is_registered_last(client):
    from MAPstore.services.shop_order import erp_internal_api

    from MAPstore.services.shop_order.main import app as order_app
    routes = [route for route in order_app.routes
              if route.path == "/internal/orders/{order_id}/detail"]
    assert len(routes) == 1
    assert routes[0].endpoint.__module__ == erp_internal_api.__name__
    assert [route.path for route in erp_internal_api.router.routes][-1] == \
        "/internal/orders/{order_id}/detail"
