"""Platform -> shop boundary contracts: RPC only, never foreign sessions."""
from __future__ import annotations

import ast
import json
from pathlib import Path

import httpx
import yaml
from fastapi import HTTPException
from starlette.responses import Response

from app.config import settings
from app.infra import service_client
from app.infra.catalog_decision_client import CatalogDecisionClient
from app.infra.erp_events_client import ErpEventsClient
from app.infra.erp_notification_client import ErpNotificationClient


ROOT = Path(__file__).resolve().parents[2]


def _imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    modules = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            modules.append(node.module)
        elif isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
    return modules


def test_platform_runtime_does_not_embed_erp_or_open_foreign_sessions():
    paths = [
        ROOT / "backend/app/main.py",
        ROOT / "backend/app/api/routes_platform_ops.py",
        ROOT / "MAPstore/backend/platform_services/shop_automation.py",
        ROOT / "agent/intelligence/trajectory_archive.py",
    ]
    violations = []
    for path in paths:
        source = path.read_text(encoding="utf-8")
        for module in _imports(path):
            if module == "MAPstore.services.shop_erp" or module.startswith(
                    "MAPstore.services.shop_erp."):
                violations.append(f"{path.name}: imports {module}")
        tree = ast.parse(source, filename=str(path))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr in {"session_for", "get_db_for"}):
                violations.append(f"{path.name}: opens foreign session")
            if (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id in {"session_for", "get_db_for"}):
                violations.append(f"{path.name}: opens foreign session")
    assert not violations, "; ".join(violations)

    platform_main = paths[0].read_text(encoding="utf-8")
    erp_main = (ROOT / "MAPstore/services/shop_erp/main.py").read_text()
    assert "outbox_loop" not in platform_main
    assert "events_internal_api.router" in erp_main
    assert "asyncio.create_task(outbox_loop())" in erp_main


def test_backend_app_has_no_shop_erp_implementation_imports():
    """Platform/shared code may call ERP DTO clients, never its implementation."""
    violations = []
    for path in sorted((ROOT / "backend/app").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for module in _imports(path):
            if module == "MAPstore.services.shop_erp" or module.startswith(
                    "MAPstore.services.shop_erp."):
                violations.append(
                    f"{path.relative_to(ROOT)} imports {module}")
        for node in ast.walk(tree):
            if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                    and node.value.startswith("MAPstore.services.shop_erp")):
                violations.append(
                    f"{path.relative_to(ROOT)} dynamically references {node.value}")
    assert not violations, "platform embeds shop-erp: " + "; ".join(violations)


def test_platform_api_and_scheduler_receive_rpc_urls_not_shop_db_credentials():
    foreign_db_keys = {
        "CATALOG_DATABASE_URL", "ORDER_DATABASE_URL",
        "SUPPORT_DATABASE_URL", "ERP_DATABASE_URL"}
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    for service in ("api", "scheduler"):
        env = compose["services"][service]["environment"]
        assert all(env[key] == "" for key in foreign_db_keys)
        assert env["DB_ALLOW_SHARED_FALLBACK"] == "false"
        assert env["CATALOG_SERVICE_URL"] == "http://shop-catalog:8000"
        assert env["ERP_SERVICE_URL"] == "http://shop-erp:8000"

    docs = yaml.safe_load_all(
        (ROOT / "backend/deploy/k8s.yaml").read_text(encoding="utf-8"))
    deployments = {
        doc["metadata"]["name"]: doc for doc in docs
        if doc and doc.get("kind") == "Deployment"
    }
    for service in ("api", "scheduler"):
        container = deployments[service]["spec"]["template"]["spec"][
            "containers"][0]
        env = {item["name"]: item.get("value") for item in container["env"]}
        assert all(env[key] == "" for key in foreign_db_keys)
        assert env["DB_ALLOW_SHARED_FALLBACK"] == "false"
        assert env["CATALOG_SERVICE_URL"] == "http://shop-catalog:8000"
        assert env["ERP_SERVICE_URL"] == "http://shop-erp:8000"


async def test_erp_event_client_sends_token_and_tenant(monkeypatch):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/dead"):
            return httpx.Response(200, json={"events": [{"id": "e-1"}]})
        if request.url.path.endswith("/replay"):
            return httpx.Response(200, json={"replayed": True})
        if request.url.path.endswith("/audit") and request.method == "POST":
            return httpx.Response(200, json={"id": "audit-1"})
        return httpx.Response(200, json={"enqueued": True})

    real = httpx.AsyncClient
    monkeypatch.setattr(
        service_client.httpx, "AsyncClient",
        lambda **kwargs: real(transport=httpx.MockTransport(handler), **kwargs))
    monkeypatch.setattr(settings, "ERP_SERVICE_URL", "http://erp-svc")
    client = ErpEventsClient()
    assert await client.dead_letters(tenant_id="t-1") == [{"id": "e-1"}]
    assert await client.replay(tenant_id="t-1", event_id="e-1") is True
    assert await client.enqueue_price_changed(
        tenant_id="t-1", product_id="p-1", old_cents=10,
        new_cents=12) is True
    assert await client.record_audit(
        tenant_id="t-1", actor_id="admin-1", actor_kind="user",
        action="payment_channel.updated", entity_type="payment_channel",
        entity_id="stripe", after={"provider": "stripe"}) == "audit-1"

    assert all(r.headers["X-Internal-Token"] == settings.INTERNAL_TOKEN
               for r in seen)
    assert seen[0].url.params["tenant_id"] == "t-1"
    assert json.loads(seen[1].content)["tenant_id"] == "t-1"
    assert json.loads(seen[2].content)["tenant_id"] == "t-1"
    audit_body = json.loads(seen[3].content)
    assert audit_body["tenant_id"] == "t-1"
    assert audit_body["actor_id"] == "admin-1"
    assert audit_body["after"] == {"provider": "stripe"}


async def test_erp_audit_write_rpc_persists_only_its_dto(db_session):
    from MAPstore.services.shop_erp import events_internal_api as api

    result = await api.write_audit(api.AuditWriteIn(
        tenant_id="tenant-a", actor_id="admin-a", actor_kind="user",
        action="payment_channel.updated", entity_type="payment_channel",
        entity_id="stripe", after={"provider": "stripe"}), db=db_session)
    assert result["id"]
    events = await api.list_audit(tenant_id="tenant-a", limit=200,
                                  db=db_session)
    assert events["events"][0]["action"] == "payment_channel.updated"
    assert events["events"][0]["entity_id"] == "stripe"


def test_platform_commerce_payment_audit_uses_erp_dto_client_only():
    source = (ROOT / "backend/app/api/routes_platform_commerce.py").read_text(
        encoding="utf-8")
    assert "from app.infra.erp_events_client import erp_events_client" in source
    assert "await erp_events_client.record_audit(" in source
    assert "MAPstore.services.shop_erp.audit" not in source
    assert "ErpAuditEvent" not in source


async def test_payment_channel_audit_failure_does_not_fail_owner_response(
        monkeypatch, caplog):
    """The Order mutation is already complete when the audit RPC is attempted."""
    from app.api.deps import AuthContext
    from app.api.routes_platform_commerce import _record_payment_channel_audit
    from starlette.requests import Request

    async def unavailable(**kwargs):
        raise HTTPException(503, "ERP events RPC unavailable")

    monkeypatch.setattr(
        "app.api.routes_platform_commerce.erp_events_client.record_audit",
        unavailable)
    scope = {"type": "http", "method": "PUT",
             "path": "/v1/platform/payment-channels/stripe", "headers": []}
    await _record_payment_channel_audit(
        Request(scope),
        AuthContext(user_id="admin-a", tenant_id="tenant-a", role="owner",
                    is_platform_admin=True),
        Response('{"provider":"stripe","secret_masked":"***"}',
                 media_type="application/json"))
    assert "audit delivery failed after owner success" in caplog.text


async def test_catalog_decision_client_is_remote_only_and_tenant_scoped(
        monkeypatch):
    client = CatalogDecisionClient()
    monkeypatch.setattr(settings, "CATALOG_SERVICE_URL", "")
    try:
        await client.context_for_run(tenant_id="t-1", run_id="r-1")
    except HTTPException as exc:
        assert exc.status_code == 503
    else:
        raise AssertionError("missing Catalog RPC URL must fail closed")

    seen = {}
    def handler(request: httpx.Request) -> httpx.Response:
        seen["request"] = request
        return httpx.Response(200, json={"decision_id": "d-1", "signals": {}})

    real = httpx.AsyncClient
    monkeypatch.setattr(
        service_client.httpx, "AsyncClient",
        lambda **kwargs: real(transport=httpx.MockTransport(handler), **kwargs))
    monkeypatch.setattr(settings, "CATALOG_SERVICE_URL", "http://catalog-svc")
    result = await client.context_for_run(tenant_id="t-1", run_id="r-1")
    assert result["decision_id"] == "d-1"
    request = seen["request"]
    assert request.headers["X-Internal-Token"] == settings.INTERNAL_TOKEN
    assert dict(request.url.params) == {"tenant_id": "t-1", "run_id": "r-1"}


async def test_erp_replay_rpc_cannot_cross_tenants(db_session):
    from MAPstore.backend.domain.erp_models import ErpOutboxEvent
    from MAPstore.services.shop_erp import events_internal_api as api

    row = ErpOutboxEvent(
        id="dead-1", tenant_id="tenant-a", event_type="price.changed",
        idempotency_key="dead-key-1", status="dead")
    db_session.add(row)
    await db_session.commit()

    try:
        await api.replay_dead(
            row.id, api.ReplayIn(tenant_id="tenant-b"), db=db_session)
    except HTTPException as exc:
        assert exc.status_code == 404
    else:
        raise AssertionError("another tenant must not replay this event")

    result = await api.replay_dead(
        row.id, api.ReplayIn(tenant_id="tenant-a"), db=db_session)
    assert result == {"replayed": True, "event_id": row.id}
    await db_session.refresh(row)
    assert row.status == "pending"


async def test_agent_decision_rpc_filters_tenant_and_returns_dto(db_session):
    from agent.domain.models import AgentDecision
    from agent.internal_api import decision_context

    db_session.add_all([
        AgentDecision(id="d-a", tenant_id="tenant-a", run_id="run-1",
                      snapshot_json={"signals": {"margin": 0.2}}),
        AgentDecision(id="d-b", tenant_id="tenant-b", run_id="run-1",
                      snapshot_json={"signals": {"margin": 0.9}}),
    ])
    await db_session.commit()
    result = await decision_context(
        tenant_id="tenant-a", run_id="run-1", db=db_session)
    assert result == {"decision_id": "d-a", "signals": {"margin": 0.2}}


async def test_erp_notification_client_sends_token_and_tenant(monkeypatch):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["request"] = request
        return httpx.Response(200, json={"messages": [{"id": "n-1"}]})

    real = httpx.AsyncClient
    monkeypatch.setattr(
        service_client.httpx, "AsyncClient",
        lambda **kwargs: real(transport=httpx.MockTransport(handler), **kwargs))
    monkeypatch.setattr(settings, "ERP_SERVICE_URL", "http://erp-svc")
    messages = await ErpNotificationClient().enqueue(
        tenant_id="tenant-a", subject="warning", body="bad data",
        idempotency_key="dq:run-1:rule-1",
        payload={"kind": "data_quality"})
    assert messages == [{"id": "n-1"}]
    request = seen["request"]
    assert request.headers["X-Internal-Token"] == settings.INTERNAL_TOKEN
    body = json.loads(request.content)
    assert body["tenant_id"] == "tenant-a"
    assert body["idempotency_key"] == "dq:run-1:rule-1"
