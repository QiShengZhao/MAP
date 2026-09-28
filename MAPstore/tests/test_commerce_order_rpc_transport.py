"""Commerce ERP→Order calls use Commerce-owned HTTP transport/config."""
import ast
import asyncio
from pathlib import Path

import pytest
from fastapi import HTTPException

from MAPstore.core import config
from MAPstore.runtime.service_client import CommerceServiceClient
from MAPstore.services.shop_erp.order_client import ErpOrderClient


ROOT = Path(__file__).resolve().parents[2]


def test_order_client_has_no_thor_transport_dependency():
    tree = ast.parse((ROOT / "MAPstore/services/shop_erp/order_client.py").read_text())
    imports = [node.module for node in ast.walk(tree)
               if isinstance(node, ast.ImportFrom)]
    assert "thor.platform.infra.service_client" not in imports
    assert ErpOrderClient.__bases__ == (CommerceServiceClient,)


def test_commerce_order_rpc_uses_namespaced_url_and_token(monkeypatch):
    calls = []

    class Response:
        status_code = 200
        content = b'{"orders": []}'
        text = ""

        def json(self):
            return {"orders": []}

    class Client:
        def __init__(self, **kwargs):
            calls.append(("timeout", kwargs["timeout"]))

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def request(self, method, url, **kwargs):
            calls.append((method, url, kwargs))
            return Response()

    monkeypatch.setattr(config.settings, "COMMERCE_ORDER_SERVICE_URL",
                        "http://order.local/")
    monkeypatch.setattr(config.settings, "COMMERCE_INTERNAL_TOKEN", "shared-boundary-key")
    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", "shared-boundary-key")
    monkeypatch.setattr("MAPstore.runtime.service_client.httpx.AsyncClient", Client)
    result = asyncio.run(ErpOrderClient()._call(
        "GET", "/internal/orders/tenant-orders", params={"tenant_id": "t-1"}))
    method, url, kwargs = calls[1]
    assert result == {"orders": []}
    assert (method, url) == (
        "GET", "http://order.local/internal/orders/tenant-orders")
    assert kwargs["headers"]["X-Internal-Token"] == "shared-boundary-key"


def test_commerce_service_client_fails_closed_without_service_url(monkeypatch):
    monkeypatch.setattr(config.settings, "COMMERCE_ORDER_SERVICE_URL", "")

    class OrderClient(CommerceServiceClient):
        url_setting = "COMMERCE_ORDER_SERVICE_URL"

    with pytest.raises(HTTPException) as error:
        asyncio.run(OrderClient()._call("POST", "/rpc", json={"id": "x"}))
    assert error.value.status_code == 503


def test_commerce_transport_retries_reads_but_never_retries_writes(monkeypatch):
    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", "commerce-owned-test-transport-token")
    monkeypatch.setattr(config.settings, "COMMERCE_ORDER_SERVICE_URL",
                        "http://order.local")
    monkeypatch.setattr("MAPstore.runtime.service_client.asyncio.sleep",
                        _no_sleep)

    class Response:
        content = b'{"detail":"temporary"}'
        text = "temporary"

        def __init__(self, status):
            self.status_code = status

        def json(self):
            return {"detail": "temporary"}

    statuses = [503, 200]
    calls = []

    class Client:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def request(self, method, url, **kwargs):
            calls.append(method)
            status = statuses.pop(0)
            return Response(status)

    monkeypatch.setattr("MAPstore.runtime.service_client.httpx.AsyncClient", Client)
    client = ErpOrderClient()
    assert asyncio.run(client._call("GET", "/read")) == {"detail": "temporary"}
    assert calls == ["GET", "GET"]

    statuses.extend([503, 200])
    calls.clear()
    with pytest.raises(HTTPException) as error:
        asyncio.run(client._call("POST", "/write", json={"id": "once"}))
    assert error.value.status_code == 503
    assert calls == ["POST"]


async def _no_sleep(_seconds):
    return None
