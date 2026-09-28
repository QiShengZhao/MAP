"""Dedicated connector auth and immutable ERP-owned outcome idempotency."""
import json
from copy import deepcopy

import httpx
import pytest
from fastapi import FastAPI, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from MAPstore.backend.domain.erp_models import ErpOutboxEvent
from MAPstore.services.shop_erp import events_internal_api as api

PATH = "/internal/erp/events/decision-settled"
SCOPE = {"tenant_id": "t1", "env": "prod", "application_id": "shop-a", "schema_version": 1}
TOKEN = "dedicated-commerce-outcome-app-a-token-at-least-32"
KEY = "decision.settled:d1:1d"


def headers(**overrides):
    return {"X-Connector-Id": "outcome-a", "X-Connector-Token": TOKEN,
            "X-Tenant-Id": "t1", "X-Environment": "prod", "X-Application-Id": "shop-a",
            "X-Connector-Schema": "1", "Idempotency-Key": KEY, **overrides}


def body():
    return {"tenant_id": "t1", "decision_id": "d1", "idempotency_key": KEY,
            "payload": {"tenant_id": "t1", "decision_id": "d1", "env": "prod",
                "window": "1d", "verdict": "hit", "observed_delta": 2.0, "baseline_value": 1.0,
                "feeds_rsi": True, "domain": "commerce", "playbook_id": "cancel",
                "observed_signal": "commerce.order.cancel_count", "confounded_reason": "",
                "settled_at": "2026-09-28T00:00:00Z"}}


@pytest.fixture
async def owner(tmp_path, monkeypatch):
    monkeypatch.setenv("COMMERCE_OUTCOME_CONNECTORS", json.dumps({"outcome-a": {
        **SCOPE, "secret_ref": "env://COMMERCE_OUTCOME_APP_A_TOKEN"}}))
    monkeypatch.setenv("COMMERCE_OUTCOME_APP_A_TOKEN", TOKEN)
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'outcomes.sqlite'}")
    async with engine.begin() as conn:
        await conn.run_sync(ErpOutboxEvent.__table__.create)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    app = FastAPI()
    app.include_router(api.router)
    async def get_db(request: Request):
        async with sessions() as db:
            yield db
    app.dependency_overrides[api.get_db_erp] = get_db
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://erp.owner.test") as client:
        yield client, sessions, monkeypatch
    await engine.dispose()


@pytest.mark.asyncio
async def test_outcome_connector_identical_retry_returns_same_durable_event(owner):
    client, sessions, _ = owner
    first = await client.post(PATH, json=body(), headers=headers())
    assert first.status_code == 200, first.text
    again = await client.post(PATH, json=body(), headers=headers())
    assert again.status_code == 200, again.text
    assert first.json() == again.json()
    assert first.json()["event_id"]
    async with sessions() as db:
        assert await db.scalar(select(func.count()).select_from(ErpOutboxEvent)) == 1
        row = await db.scalar(select(ErpOutboxEvent))
        assert row.payload["outcome_provenance"] == SCOPE
        assert row.payload["observed_delta"] == 2.0


@pytest.mark.asyncio
@pytest.mark.parametrize("supplied", [{}, {"X-Internal-Token": "internal-token"},
    {"Authorization": "Bearer user.jwt.token"}, {"X-Service-Identity": "thor-outcomes", "X-Internal-Token": TOKEN}])
async def test_outcome_connector_cannot_bypass_dedicated_auth(owner, supplied):
    client, _, _ = owner
    result = await client.post(PATH, json=body(), headers=supplied)
    assert result.status_code in {401, 403}, result.text


@pytest.mark.asyncio
@pytest.mark.parametrize("registered_thor", [False, True])
async def test_outcome_connector_rejects_other_valid_service_credentials(owner, registered_thor):
    client, _, monkeypatch = owner
    generic_token = "valid-commerce-internal-secret-at-least32"
    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", generic_token)
    supplied = {"X-Internal-Token": generic_token}
    if registered_thor:
        service_token = "valid-thor-outcome-service-token-at-least32"
        monkeypatch.setenv("COMMERCE_THOR_SERVICE_CREDENTIALS", json.dumps({"thor-outcome": {
            "token": service_token, "scopes": ["outcome"]}}))
        supplied = {"X-Internal-Token": service_token, "X-Service-Identity": "thor-outcome"}
    result = await client.post(PATH, json=body(), headers=supplied)
    assert result.status_code == 401, result.text


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [("X-Connector-Id", "unknown"),
    ("X-Connector-Token", "wrong-secret"), ("X-Tenant-Id", "t2"), ("X-Environment", "sim"),
    ("X-Application-Id", "shop-b"), ("X-Connector-Schema", "2")])
async def test_outcome_connector_denies_wrong_scope(owner, field, value):
    client, _, _ = owner
    result = await client.post(PATH, json=body(), headers=headers(**{field: value}))
    assert result.status_code == 403, result.text


@pytest.mark.asyncio
@pytest.mark.parametrize("field", list(headers()))
async def test_outcome_connector_denies_duplicate_headers_even_if_identical(owner, field):
    client, _, _ = owner
    result = await client.post(PATH, json=body(), headers=list(headers().items()) + [(field.lower(), headers()[field])])
    assert result.status_code == 403, result.text


@pytest.mark.asyncio
@pytest.mark.parametrize("field", list(headers()))
async def test_outcome_connector_requires_every_scope_and_idempotency_header(owner, field):
    client, _, _ = owner
    supplied = headers()
    del supplied[field]
    result = await client.post(PATH, json=body(), headers=supplied)
    assert result.status_code in {401, 403}, result.text


@pytest.mark.asyncio
async def test_outcome_connector_revoked_grant_is_not_cached(owner):
    client, _, monkeypatch = owner
    assert (await client.post(PATH, json=body(), headers=headers())).status_code == 200
    monkeypatch.setenv("COMMERCE_OUTCOME_CONNECTORS", "{}")
    result = await client.post(PATH, json=body(), headers=headers())
    assert result.status_code == 403, result.text


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["payload", "header", "tenant", "env", "schema", "application"])
async def test_outcome_connector_binds_payload_scope_and_idempotency(owner, change):
    client, sessions, monkeypatch = owner
    first = await client.post(PATH, json=body(), headers=headers())
    assert first.status_code == 200, first.text
    modified, supplied = deepcopy(body()), headers()
    expected = 422
    if change == "payload":
        modified["payload"]["observed_delta"] = 99
        expected = 409
    elif change == "header":
        supplied["Idempotency-Key"] = "decision.settled:other:1d"
    elif change in {"tenant", "env"}:
        modified["payload"]["tenant_id" if change == "tenant" else "env"] = "t2" if change == "tenant" else "sim"
    elif change == "schema":
        modified["payload"]["schema_version"] = 2
    else:
        monkeypatch.setenv("COMMERCE_OUTCOME_CONNECTORS", json.dumps({"outcome-a": {
            **SCOPE, "application_id": "shop-b", "secret_ref": "env://COMMERCE_OUTCOME_APP_A_TOKEN"}}))
        supplied["X-Application-Id"] = "shop-b"
        expected = 409
    result = await client.post(PATH, json=modified, headers=supplied)
    assert result.status_code == expected, result.text
    async with sessions() as db:
        assert await db.scalar(select(func.count()).select_from(ErpOutboxEvent)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("configuration", ["not-json", '{"outcome-a": {}, "outcome-a": {}}',
    json.dumps({"outcome-a": {**SCOPE, "secret_ref": "env://COMMERCE_INTERNAL_TOKEN"}}),
    json.dumps({"outcome-a": {**SCOPE, "secret_ref": "env://COMMERCE_OUTCOME_APP_A_TOKEN", "token": TOKEN}})])
async def test_outcome_connector_rejects_invalid_or_inline_global_credentials(owner, configuration):
    client, _, monkeypatch = owner
    monkeypatch.setenv("COMMERCE_OUTCOME_CONNECTORS", configuration)
    result = await client.post(PATH, json=body(), headers=headers())
    assert result.status_code == 503, result.text


def test_outcome_connector_replaces_only_decision_settled_generic_gate():
    from MAPstore.services.shop_erp import connector_api
    route = next(r for r in api.router.routes if r.path == PATH)
    deps = {d.call for d in route.dependant.dependencies}
    assert api.verify_internal not in deps
    assert connector_api.authorize_outcome_connector in deps
    for route in api.router.routes:
        if route.path != PATH:
            assert api.verify_internal in {d.call for d in route.dependant.dependencies}
