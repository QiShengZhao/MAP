"""Public Commerce administration stays mounted, authenticated and owner-routed."""
import ast
from pathlib import Path

import pytest


def test_every_commerce_facade_route_is_mounted():
    from thor.platform.main import app
    from thor.platform.api.routes_platform_commerce import router

    public = {(route.path, method) for route in app.routes
              for method in getattr(route, "methods", ())}
    for route in router.routes:
        for method in route.methods:
            assert ("/v1/platform" + route.path, method) in public


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["payment-channels", "shops", "orders", "products", "payouts"])
async def test_public_commerce_admin_requires_authentication(client, path):
    response = await client.get(f"/v1/platform/{path}")
    assert response.status_code == 401, response.text


@pytest.mark.asyncio
async def test_member_cannot_administer_commerce_and_missing_owner_fails_closed(
        client, db_session, monkeypatch):
    from sqlalchemy import select
    from thor.domain.models import User
    from thor_platform.config import settings

    credentials = {"email": "commerce-contract@example.com", "password": "Str0ng!Passw0rd"}
    registered = await client.post("/v1/auth/register", json={
        **credentials, "tenant_name": "commerce-contract",
    })
    assert registered.status_code == 201, registered.text
    token = (await client.post("/v1/auth/login", json=credentials)).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    for path in ("payment-channels", "shops", "orders", "products", "payouts"):
        response = await client.get(f"/v1/platform/{path}", headers=headers)
        assert response.status_code == 403, response.text

    user = await db_session.scalar(select(User).where(User.email == credentials["email"]))
    user.is_platform_admin = True
    await db_session.commit()
    token = (await client.post("/v1/auth/login", json=credentials)).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    monkeypatch.setattr(settings, "ORDER_SERVICE_URL", "")
    response = await client.get("/v1/platform/payment-channels", headers=headers)
    assert response.status_code == 503, response.text


def test_facade_does_not_import_commerce_database_models():
    from thor.platform.api import routes_platform_commerce

    tree = ast.parse(Path(routes_platform_commerce.__file__).read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert not (node.module or "").startswith("MAPstore")
        elif isinstance(node, ast.Import):
            assert all(not name.name.startswith("MAPstore") for name in node.names)


@pytest.mark.asyncio
async def test_erp_audit_transport_copies_metadata_and_preserves_trace(monkeypatch):
    from thor.platform.infra import erp_events_client as module
    from thor_platform.config import settings

    monkeypatch.setattr(settings, "ERP_SERVICE_URL", "http://shop-erp")
    monkeypatch.setattr(module, "get_trace_id", lambda: "request-123")
    client = module.ErpEventsClient()
    calls = []

    async def call(method, path, **kwargs):
        calls.append((method, path, kwargs))
        return {"id": "audit-1", "events": []}

    monkeypatch.setattr(client, "_call", call)
    metadata = {"source": "platform_commerce_facade"}
    assert await client.record_audit(tenant_id="tenant-1", actor_id="user-1",
                                     actor_kind="user", action="payment_channel.viewed",
                                     metadata=metadata) == "audit-1"
    assert calls[-1][2]["json"]["metadata"] == {**metadata, "request_id": "request-123"}
    assert metadata == {"source": "platform_commerce_facade"}
    await client.record_audit(tenant_id="tenant-1", actor_id="user-1",
                              actor_kind="user", action="payment_channel.viewed",
                              metadata={"request_id": "origin-request"})
    assert calls[-1][2]["json"]["metadata"]["request_id"] == "origin-request"
    assert await client.dead_letters(tenant_id="tenant-1") == []
    assert calls[-1] == ("GET", "/internal/erp/events/dead",
                         {"params": {"tenant_id": "tenant-1", "limit": 100}})
