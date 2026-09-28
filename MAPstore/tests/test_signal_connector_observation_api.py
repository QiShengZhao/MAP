"""Commerce owns signal provenance and connector service authorization."""
import json
import importlib.util
import importlib
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI, Request
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from MAPstore.backend.domain.erp_models import ErpOutboxEvent
from MAPstore.services.shop_catalog import internal_api

NOW = datetime.now(timezone.utc).replace(tzinfo=None)
SCOPE = {"tenant_id": "t1", "env": "prod", "application_id": "shop-a"}
TOKEN = "commerce-connector-signal-secret-at-least-32-bytes"
PATH = "/internal/erp/events/signals/observations/v1"


def auth_headers(**overrides):
    return {"X-Connector-Id": "connector-a", "X-Connector-Token": TOKEN,
            "X-Tenant-Id": "t1", "X-Environment": "prod",
            "X-Application-Id": "shop-a", "X-Connector-Schema": "1", **overrides}


def body(**overrides):
    return {"schema_version": 1, **SCOPE, "source_id": "orders-a",
            "after_published_at": None, "after_id": "", "limit": 1, **overrides}


@pytest.fixture
async def owner(tmp_path, monkeypatch):
    monkeypatch.setenv("COMMERCE_SIGNAL_PROVENANCE", json.dumps({"t1": {"schema_version": 1, **SCOPE}}))
    monkeypatch.setenv("COMMERCE_SIGNAL_CONNECTORS", json.dumps({"connector-a": {
        **SCOPE, "source_id": "orders-a", "schema_version": 1,
        "secret_ref": "env://COMMERCE_SIGNAL_APP_A_TOKEN"}}))
    monkeypatch.setenv("COMMERCE_SIGNAL_APP_A_TOKEN", TOKEN)
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'commerce-owner.sqlite'}")
    async with engine.begin() as db:
        await db.run_sync(ErpOutboxEvent.__table__.create)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with sessions() as db:
        for i, scope in enumerate((SCOPE, SCOPE, {**SCOPE, "env": "sim"},
                                  {**SCOPE, "application_id": "shop-b"}, {**SCOPE, "tenant_id": "t2"})):
            db.add(ErpOutboxEvent(id=f"e{i}", tenant_id=scope["tenant_id"],
                event_type="order.cancelled", idempotency_key=f"k{i}", status="published",
                payload={"order_id": f"o{i}", "signal_provenance": {"schema_version": 1, **scope}},
                created_at=NOW - timedelta(minutes=2), published_at=NOW - timedelta(minutes=1)))
        await db.commit()
    app = FastAPI()
    assert importlib.util.find_spec("MAPstore.services.shop_erp.connector_api"), "ERP-owned observation router missing"
    api = importlib.import_module("MAPstore.services.shop_erp.connector_api")
    app.include_router(api.router)
    async def get_db(request: Request):
        async with sessions() as db:
            yield db
    # Override whichever owner-bound dependency the versioned route installs.
    route = next((r for r in api.router.routes if r.path == PATH), None)
    if route:
        for dep in route.dependant.dependencies:
            if dep.name == "db":
                app.dependency_overrides[dep.call] = get_db
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://catalog.owner.test") as client:
        yield client, sessions, monkeypatch
    await engine.dispose()


@pytest.mark.asyncio
async def test_signal_owner_pages_only_authorized_application_environment_and_tenant(owner):
    client, _, _ = owner
    headers = auth_headers()
    first = await client.post(PATH, json=body(), headers=headers)
    assert first.status_code == 200, first.text
    data = first.json()
    assert [e["id"] for e in data["events"]] == ["e0"]
    assert data["has_more"] is True
    assert {k: data[k] for k in SCOPE} == SCOPE
    assert data["schema_version"] == 1
    assert set(data["events"][0]["payload"]) == {"order_id"}
    second = await client.post(PATH, json=body(after_id=data["next_id"],
        after_published_at=data["next_published_at"]), headers=headers)
    assert second.status_code == 200, second.text
    assert [e["id"] for e in second.json()["events"]] == ["e1"]
    assert second.json()["has_more"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [("tenant_id", "t2"), ("env", "sim"),
    ("application_id", "shop-b"), ("source_id", "orders-b")])
async def test_signal_owner_denies_cross_scope_even_with_valid_connector_secret(owner, field, value):
    client, _, _ = owner
    result = await client.post(PATH, json=body(**{field: value}),
        headers=auth_headers())
    assert result.status_code == 403, result.text


@pytest.mark.asyncio
@pytest.mark.parametrize("headers", [{}, {"X-Internal-Token": "global-internal-token"},
    {"Authorization": "Bearer user.jwt.token"},
    {"X-Connector-Id": "connector-a", "X-Connector-Token": "bad-secret"}])
async def test_signal_owner_requires_dedicated_connector_service_secret(owner, headers):
    client, _, _ = owner
    result = await client.post(PATH, json=body(), headers=headers)
    assert result.status_code in {401, 403}, result.text


@pytest.mark.asyncio
@pytest.mark.parametrize("provenance", [None, {"schema_version": 2, **SCOPE},
    {"schema_version": 1, **SCOPE, "tenant_id": "t2"}])
async def test_signal_owner_missing_or_invalid_provenance_fails_closed(owner, provenance):
    client, sessions, _ = owner
    async with sessions() as db:
        row = await db.get(ErpOutboxEvent, "e0")
        row.payload = {"order_id": "o0", **({"signal_provenance": provenance} if provenance else {})}
        await db.commit()
    result = await client.post(PATH, json=body(),
        headers=auth_headers())
    assert result.status_code == 503, result.text


@pytest.mark.asyncio
async def test_signal_owner_reloads_grants_and_rejects_unsupported_schema(owner):
    client, _, monkeypatch = owner
    headers = auth_headers()
    result = await client.post(PATH, json=body(schema_version=2), headers=headers)
    assert result.status_code == 422, result.text
    monkeypatch.setenv("COMMERCE_SIGNAL_CONNECTORS", "{}")
    result = await client.post(PATH, json=body(), headers=headers)
    assert result.status_code == 403, result.text


@pytest.mark.asyncio
@pytest.mark.parametrize("wire_request", [body(limit=501), body(schema_version=True),
    body(after_id="e0"), body(after_published_at="2026-09-28T00:00:00Z"),
    body(after_id="e0", after_published_at="2026-09-28T00:00:00")])
async def test_signal_owner_rejects_unbounded_or_incomplete_versioned_requests(owner, wire_request):
    client, _, _ = owner
    result = await client.post(PATH, json=wire_request,
        headers=auth_headers())
    assert result.status_code == 422, result.text


@pytest.mark.asyncio
async def test_signal_owner_does_not_accept_global_secret_reference(owner):
    client, _, monkeypatch = owner
    monkeypatch.setenv("COMMERCE_SIGNAL_CONNECTORS", json.dumps({"connector-a": {
        **SCOPE, "schema_version": 1, "source_id": "orders-a", "secret_ref": "env://INTERNAL_TOKEN"}}))
    result = await client.post(PATH, json=body(),
        headers=auth_headers())
    assert result.status_code == 503, result.text


def test_signal_catalog_has_no_observation_route_or_erp_session():
    assert not any(r.path.endswith("/observations/v1") for r in internal_api.router.routes)
    assert not hasattr(internal_api, "get_db_signals")
    from MAPstore.services.shop_catalog import signal_events
    assert not hasattr(signal_events, "ErpOutboxEvent")


@pytest.mark.asyncio
@pytest.mark.parametrize("header", list(auth_headers()))
async def test_signal_owner_rejects_duplicate_scope_or_credentials(owner, header):
    client, _, _ = owner
    headers = list(auth_headers().items()) + [(header.lower(), auth_headers()[header])]
    result = await client.post(PATH, json=body(), headers=headers)
    assert result.status_code == 403, result.text


@pytest.mark.asyncio
@pytest.mark.parametrize("header,value", [("X-Tenant-Id", "t2"),
    ("X-Environment", "sim"), ("X-Application-Id", "shop-b"), ("X-Connector-Schema", "2")])
async def test_signal_owner_denies_header_scope_mismatch(owner, header, value):
    client, _, _ = owner
    result = await client.post(PATH, json=body(), headers=auth_headers(**{header: value}))
    assert result.status_code == 403, result.text


@pytest.mark.asyncio
async def test_signal_owner_unmapped_source_cannot_report_a_fake_zero(owner):
    client, sessions, monkeypatch = owner
    from sqlalchemy import delete
    async with sessions() as db:
        await db.execute(delete(ErpOutboxEvent))
        await db.commit()
    monkeypatch.delenv("COMMERCE_SIGNAL_PROVENANCE", raising=False)
    result = await client.post(PATH, json=body(), headers=auth_headers())
    assert result.status_code == 503, result.text


@pytest.mark.asyncio
async def test_signal_catalog_legacy_endpoint_proxies_erp_dto_without_opening_database(monkeypatch):
    from MAPstore.services.shop_catalog import signal_events
    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", "owned-commerce-internal-at-least-32-bytes")
    calls = []
    async def rpc(method, path, *, json):
        calls.append((method, path, json))
        return {"events": [], "has_more": False, "next_id": "", "next_published_at": None}
    monkeypatch.setattr(signal_events.commerce_erp_events_client, "_call", rpc)
    app = FastAPI()
    app.include_router(internal_api.router)
    async def forbidden_db():
        pytest.fail("Catalog signal proxy must never open a database")
        yield
    app.dependency_overrides[internal_api.get_db] = forbidden_db
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://catalog.owner.test") as client:
        result = await client.get("/internal/catalog/signals/published-events?limit=2",
            headers={"X-Internal-Token": "owned-commerce-internal-at-least-32-bytes"})
    assert result.status_code == 200, result.text
    assert calls == [("POST", "/internal/erp/events/signals/published-events",
                      {"after_published_at": None, "after_id": "", "limit": 2})]


def test_signal_erp_main_installs_owner_router():
    # Inspect the exact hook without starting any production worker/DB engine.
    import ast
    from pathlib import Path
    tree = ast.parse((Path(__file__).resolve().parents[1] / "services/shop_erp/main.py").read_text())
    assert any(isinstance(node, ast.Call) and ast.unparse(node.func) == "app.include_router"
               and node.args and ast.unparse(node.args[0]) == "connector_api.router" for node in ast.walk(tree))
