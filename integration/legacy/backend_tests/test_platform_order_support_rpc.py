"""Platform scheduler/billing boundaries for Order and Support services."""
from __future__ import annotations

import ast
import json
from pathlib import Path

import httpx
import pytest
from fastapi import HTTPException

from thor.core.config import settings
from thor.platform.infra import service_client
from thor.platform.infra.service_client import OrderClient, SupportClient

ROOT = Path(__file__).resolve().parents[3]


def _modules(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    result = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            result.append(node.module)
        elif isinstance(node, ast.Import):
            result.extend(alias.name for alias in node.names)
    return result


def test_platform_payment_and_scheduler_use_only_clients():
    for rel in ("thor/platform/api/routes_billing.py",
                "thor/scheduling/commerce_jobs.py"):
        modules = _modules(ROOT / rel)
        assert not any(module.startswith("MAPstore.services.shop_order")
                       or module.startswith("MAPstore.services.shop_support")
                       for module in modules), (rel, modules)


@pytest.mark.asyncio
async def test_order_and_support_rpc_send_token_and_scope(monkeypatch):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("cancel-unpaid"):
            return httpx.Response(200, json={"cancelled": 2, "confirmed": 1})
        if request.url.path.endswith("sla-breaches"):
            return httpx.Response(200, json={"marked": 3})
        return httpx.Response(200, json={"found": True, "order_no": "SHOP-1"})

    real = httpx.AsyncClient
    monkeypatch.setattr(
        service_client.httpx, "AsyncClient",
        lambda **kwargs: real(transport=httpx.MockTransport(handler), **kwargs))
    monkeypatch.setattr(settings, "ORDER_SERVICE_URL", "http://order-svc")
    monkeypatch.setattr(settings, "SUPPORT_SERVICE_URL", "http://support-svc")

    order = OrderClient()
    support = SupportClient()
    assert await order.confirm_payment("SHOP-1", "pi-1", tenant_id="tenant-a")
    assert await order.reconcile_refund("pi-1", 20, 100,
                                        tenant_id="tenant-a") == "SHOP-1"
    assert await order.cancel_unpaid(cutoff="2026-08-21T00:00:00") == {
        "cancelled": 2, "confirmed": 1}
    assert await support.scan_sla_breaches(
        now="2026-08-21T00:00:00", tenant_id="tenant-a") == 3

    assert all(req.headers["X-Internal-Token"] == settings.INTERNAL_TOKEN
               for req in seen)
    assert json.loads(seen[0].content)["tenant_id"] == "tenant-a"
    assert json.loads(seen[1].content)["tenant_id"] == "tenant-a"
    assert json.loads(seen[3].content)["tenant_id"] == "tenant-a"


@pytest.mark.asyncio
async def test_order_and_support_fail_closed_without_rpc(monkeypatch):
    monkeypatch.setattr(settings, "ORDER_SERVICE_URL", "")
    monkeypatch.setattr(settings, "SUPPORT_SERVICE_URL", "")
    monkeypatch.setattr(settings, "DB_ALLOW_SHARED_FALLBACK", False)
    with pytest.raises(HTTPException) as order_error:
        await OrderClient().confirm_payment("SHOP-1", "pi-1")
    with pytest.raises(HTTPException) as support_error:
        await SupportClient().scan_sla_breaches(now="2026-08-21T00:00:00")
    assert order_error.value.status_code == 503
    assert support_error.value.status_code == 503
