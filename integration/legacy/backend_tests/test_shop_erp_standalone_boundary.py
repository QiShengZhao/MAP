"""Default shop-erp keeps Agent integration behind the internal MCP boundary."""

import builtins
from contextlib import asynccontextmanager

import pytest

from MAPstore.core.config import settings
from MAPstore.backend.domain.erp_models import ErpOutboxEvent
from MAPstore.services.shop_erp import events as ev


@pytest.mark.asyncio
async def test_standalone_erp_publishes_inventory_event_without_agent_runtime(
        db_session, monkeypatch):
    event = ErpOutboxEvent(
        tenant_id="standalone-erp",
        event_type="inventory.adjusted",
        idempotency_key="standalone-inventory-adjusted-1",
        payload={"product_id": "p-1", "delta": -1},
    )
    db_session.add(event)
    await db_session.commit()

    @asynccontextmanager
    async def session_for(_db_name):
        yield db_session

    published = []

    async def redis_publish(channel, message):
        published.append((channel, message))

    monkeypatch.setattr(settings, "SERVICE_ROLE", "shop-erp")
    monkeypatch.setattr(ev.db_mod, "session_for", session_for)
    monkeypatch.setattr(ev.redis_client, "publish", redis_publish)

    real_import = builtins.__import__

    def reject_agent_dispatch(name, *args, **kwargs):
        if name == "MAPstore.services.shop_erp.agent_dispatch":
            raise AssertionError("standalone shop-erp imported Agent dispatch")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", reject_agent_dispatch)

    assert await ev.publish_pending_events() == 1
    await db_session.refresh(event)
    assert event.status == "published"
    assert len(published) == 1
    assert published[0][0] == "erp:events:standalone-erp"
    assert "agent_run_id" not in (event.payload or {})


def test_shop_erp_role_disables_legacy_agent_dispatch(monkeypatch):
    """The deployable ERP role must not load the removed Agent extension."""
    monkeypatch.setattr(settings, "SERVICE_ROLE", "shop-erp")
    assert ev._agent_dispatch_enabled() is False


def test_commerce_apps_keep_only_the_mcp_interop_boundary():
    """Default commerce apps expose MCP, never direct Agent facades."""
    from MAPstore.services.shop_erp.main import app as erp_app
    from MAPstore.services.shop_order.main import app as order_app
    from MAPstore.services.shop_erp.mcp_server import TOOLS as erp_tools
    from MAPstore.services.shop_order.mcp_server import TOOLS as order_tools

    erp_paths = {route.path for route in erp_app.routes}
    order_paths = {route.path for route in order_app.routes}
    assert "/mcp" in erp_paths
    assert "/mcp" in order_paths
    forbidden_erp_prefixes = (
        "/v1/erp/agent", "/v1/erp/distribution", "/v1/erp/purchase/patrol",
    )
    assert not any(path.startswith(forbidden_erp_prefixes)
                   for path in erp_paths)

    # ERP's MCP adapter is intentionally limited to tenant-scoped, read-only
    # commerce facts.  Supplier import and distribution are first-class ERP
    # preview/apply flows, never Agent-side MCP shortcuts.
    assert {tool["name"] for tool in erp_tools} == {
        "product.search", "inventory.get_available", "replenishment.suggest",
        "supplier.list_offers", "purchase.list", "purchase.track",
    }
    assert all(tool.get("annotations", {}).get("readOnlyHint", True)
               for tool in erp_tools)

    # The order MCP is the intentional Agent→commerce integration point, but
    # its default surface is observation-only.  Metadata alone is never an
    # authorization mechanism for money or fulfillment mutations.
    order_by_name = {tool["name"]: tool for tool in order_tools}
    assert "orders.search" in order_by_name
    assert not {"fulfillment.create_shipment", "refunds.execute"} & set(
        order_by_name)
    assert all(tool["annotations"]["readOnlyHint"] is True
               for tool in order_tools)


@pytest.mark.asyncio
async def test_order_mcp_rejects_removed_mutating_tools(monkeypatch):
    """A caller cannot turn approval metadata into a write capability."""
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from MAPstore.runtime.auth import AuthContext
    from MAPstore.services.shop_order import mcp_server as order_mcp

    class NoopDb:
        bind = None

    app = FastAPI()
    app.include_router(order_mcp.router)
    app.dependency_overrides[order_mcp.get_db_order] = lambda: NoopDb()

    async def fake_auth(request, cred, db):
        return AuthContext(user_id="operator-1", tenant_id="tenant-1",
                           role="owner")

    monkeypatch.setattr(order_mcp, "get_auth", fake_auth)
    async with AsyncClient(transport=ASGITransport(app=app),
                           base_url="http://shop-order") as client:
        for name in ("fulfillment.create_shipment", "refunds.execute"):
            response = await client.post("/mcp", headers={
                "Authorization": "Bearer test-token"}, json={
                "jsonrpc": "2.0", "id": name, "method": "tools/call",
                "params": {"name": name, "arguments": {}},
            })
            assert response.status_code == 200
            payload = response.json()
            assert payload["error"]["code"] == -32602
            assert "unknown tool" in payload["error"]["message"]
