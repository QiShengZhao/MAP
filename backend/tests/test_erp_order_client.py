"""Contract tests for the ERP -> shop-order boundary client."""
import httpx
import pytest
import ast
from pathlib import Path
from fastapi import HTTPException

from app.config import settings
from app.infra import service_client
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


async def test_remote_apac_configuration_uses_order_dtos(monkeypatch):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path,
                     dict(request.url.params), request.read().decode()))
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
    await client.upsert_tax_rule("tenant-1", {
        "country": "SG", "regime": "sg_gst", "rate_bps": 900})
    assert await client.list_tax_rules("tenant-1", country="SG") == [{
        "country": "SG", "rate_bps": 900}]
    assert [row[:3] for row in seen] == [
        ("PUT", "/internal/orders/payment-methods", {"tenant_id": "tenant-1"}),
        ("GET", "/internal/orders/payment-methods", {
            "tenant_id": "tenant-1", "country": "SG", "currency": "",
            "cod": ""}),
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
    assert "app.domain.models" not in imports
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
