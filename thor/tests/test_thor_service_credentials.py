"""Thor adapters emit independently provisioned, identity-bound credentials."""
from __future__ import annotations

import importlib
import importlib.util
import json

import httpx
import pytest
from fastapi import HTTPException, Request


TOKEN = "thor-platform-commerce-credential-0000001"


@pytest.fixture(autouse=True)
def owned_credentials(monkeypatch):
    monkeypatch.setenv("ENV", "test")
    monkeypatch.setenv("THOR_COMMERCE_SERVICE_TOKEN", TOKEN)
    monkeypatch.setenv("THOR_COMMERCE_SERVICE_IDENTITY", "thor-platform")
    monkeypatch.setenv("INTERNAL_TOKEN", "thor-internal-credential-00000000000001")


def credentials():
    name = "thor.core.service_credentials"
    assert importlib.util.find_spec(name) is not None, "Thor must own independent Commerce connector credentials"
    return importlib.import_module(name)


def test_connector_credentials_are_distinct_and_bound_to_identity():
    headers = credentials().thor_commerce_service_headers()
    assert headers == {"X-Internal-Token": TOKEN, "X-Service-Identity": "thor-platform"}


@pytest.mark.parametrize("field", ["THOR_COMMERCE_SERVICE_TOKEN", "THOR_COMMERCE_SERVICE_IDENTITY"])
def test_missing_connector_credentials_never_fall_back_to_thor_token(monkeypatch, field):
    monkeypatch.delenv(field)
    with pytest.raises(HTTPException) as error:
        credentials().thor_commerce_service_headers()
    assert error.value.status_code == 503


@pytest.mark.parametrize("token", ["short", "thor-internal-credential-00000000000001"])
def test_production_short_or_reused_connector_token_fails_closed(monkeypatch, token):
    monkeypatch.setenv("ENV", "production")
    monkeypatch.setenv("THOR_COMMERCE_SERVICE_TOKEN", token)
    with pytest.raises(HTTPException) as error:
        credentials().thor_commerce_service_headers()
    assert error.value.status_code == 503


def test_connector_revocation_takes_effect_without_restart(monkeypatch):
    module = credentials()
    module.thor_commerce_service_headers()
    monkeypatch.setenv("THOR_COMMERCE_SERVICE_TOKEN", "")
    with pytest.raises(HTTPException) as error:
        module.thor_commerce_service_headers()
    assert error.value.status_code == 503


def transport(monkeypatch, owner):
    actual = httpx.AsyncClient
    options = []

    def client(*args, **kwargs):
        options.append(kwargs.copy())
        return actual(*args, transport=httpx.MockTransport(owner), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client)
    return options


@pytest.mark.asyncio
async def test_every_thor_commerce_adapter_uses_distinct_credentials_and_ignores_proxy_env(monkeypatch):
    from thor.core.config import settings
    from thor.platform.infra.order_payment_client import OrderPaymentClient
    from thor.platform.infra.erp_events_client import ErpEventsClient
    from thor.platform.infra.erp_notification_client import ErpNotificationClient
    from thor.platform.infra.catalog_decision_client import CatalogDecisionClient
    from thor.platform.infra.commerce_admin_client import CommerceAdminClient

    for name in ("ORDER_SERVICE_URL", "ERP_SERVICE_URL", "CATALOG_SERVICE_URL"):
        monkeypatch.setattr(settings, name, "http://commerce.test")
    seen = []

    def owner(request):
        seen.append(request)
        return httpx.Response(200, json={"found": True, "claimed": True, "enqueued": True})

    options = transport(monkeypatch, owner)
    payment = OrderPaymentClient()
    await payment.claim_webhook_event(provider="stripe", event_id="evt-1")
    await payment.confirm_payment("SHOP-1", "pay-1")
    await payment.stripe_webhook(b'{"raw": 1}', "sig-1")
    events = ErpEventsClient()
    await events.audit_events()
    await events.dead_letters(tenant_id="t-1")
    await events.enqueue_decision_settled(tenant_id="t-1", decision_id="d-1", idempotency_key="k-1", payload={})
    await events.enqueue_price_changed(tenant_id="t-1", product_id="p-1", old_cents=1, new_cents=2)
    await events.record_audit(tenant_id="t-1", actor_id="a-1", actor_kind="agent", action="settled")
    await ErpNotificationClient().enqueue(tenant_id="t-1", idempotency_key="n-1")
    await CatalogDecisionClient().context_for_run(tenant_id="t-1", run_id="r-1")
    admin = CommerceAdminClient("order", "ORDER_SERVICE_URL")
    await admin.request_json("GET", "/internal/platform-admin/overview")
    req = Request({"type": "http", "method": "POST", "path": "/v1/platform/payouts/webhook",
                   "headers": [(b"x-service-identity", b"spoofed-app"), (b"x-internal-token", b"spoofed-token")],
                   "query_string": b""}, receive=_body)
    await admin.forward_provider_webhook(req)
    forward_req = Request({"type": "http", "method": "GET", "path": "/v1/platform/overview",
                           "headers": [], "query_string": b""}, receive=_body)
    await admin.forward(forward_req, platform_tenant_id="t-1")
    assert len(seen) == 13
    for request in seen:
        assert request.headers["x-internal-token"] == TOKEN
        assert request.headers["x-service-identity"] == "thor-platform"
    assert all(option.get("trust_env") is False for option in options)
    assert seen[2].read() == b'{"raw": 1}'
    assert seen[2].headers["stripe-signature"] == "sig-1"


async def _body():
    return {"type": "http.request", "body": b"provider-bytes", "more_body": False}


@pytest.mark.asyncio
async def test_thor_connector_never_retries_writes_or_accepts_caller_auth_headers(monkeypatch):
    from thor.core.config import settings
    from thor.platform.infra.order_payment_client import OrderPaymentClient
    monkeypatch.setattr(settings, "ORDER_SERVICE_URL", "http://commerce.test")
    seen = []

    def owner(request):
        seen.append(request)
        return httpx.Response(503, json={"detail": "unavailable"})

    options = transport(monkeypatch, owner)
    with pytest.raises(HTTPException) as error:
        await OrderPaymentClient().confirm_payment("SHOP-1", "pay-1")
    assert error.value.status_code == 503
    assert len(seen) == 1
    assert options[0].get("trust_env") is False
    with pytest.raises(HTTPException) as error:
        await OrderPaymentClient()._call("POST", "/internal/orders/payment/confirm",
                                        headers={"x-internal-token": "spoofed", "X-Service-Identity": "thor-observer"})
    assert error.value.status_code == 403
    assert len(seen) == 1


def test_thor_connector_credentials_are_environment_owned_settings(monkeypatch):
    from thor.core.config import Settings
    settings = Settings(_env_file=None)
    assert getattr(settings, "THOR_COMMERCE_SERVICE_TOKEN", None) == TOKEN
    assert getattr(settings, "THOR_COMMERCE_SERVICE_IDENTITY", None) == "thor-platform"


def test_platform_client_has_no_retired_commerce_identity_or_shop_authority():
    from thor.platform.infra.service_client import PlatformClient
    for name in ("erp_identity", "platform_tenant_id", "seller_shop_by_slug",
                 "seller_shop_by_tenant", "ensure_platform_shop", "apply_seller_shop",
                 "list_active_seller_shops"):
        assert not hasattr(PlatformClient, name)
    for name in ("record_usage", "resolve_agent_account", "user_brief"):
        assert callable(getattr(PlatformClient, name))


@pytest.mark.parametrize("path,field,identity", [
    ("/internal/platform/analytics/query", "COMMERCE_THOR_ANALYTICS_TOKEN", "commerce-analytics-connector"),
    ("/internal/platform/model/chat", "COMMERCE_THOR_MODEL_TOKEN", "commerce-model-connector"),
])
def test_commerce_rpc_token_has_only_its_exact_method_path_identity_and_no_internal_authority(monkeypatch, path, field, identity):
    module = credentials()
    token = "distinct-commerce-rpc-credential-0000000001"
    monkeypatch.setenv(field, token)
    def req(method="POST", route=path, service=identity):
        return Request({"type": "http", "method": method, "path": route,
                        "headers": [(b"x-internal-token", token.encode()),
                                    (b"x-service-identity", service.encode())], "query_string": b""})
    module.require_commerce_thor_rpc(req(), token)
    for request in (req("GET"), req(route="/internal/agent/resolve"), req(service="commerce-agent-connector")):
        with pytest.raises(HTTPException) as error:
            module.require_commerce_thor_rpc(request, token)
        assert error.value.status_code == 403
    with pytest.raises(HTTPException) as error:
        module.require_thor_internal_request(req(), token)
    assert error.value.status_code == 403
    with pytest.raises(HTTPException) as error:
        module.require_commerce_thor_rpc(req(), TOKEN)
    assert error.value.status_code == 403
    duplicate = req()
    duplicate.scope["headers"].append((b"x-service-identity", identity.encode()))
    with pytest.raises(HTTPException) as error:
        module.require_commerce_thor_rpc(duplicate, token)
    assert error.value.status_code == 403
    monkeypatch.delenv(field)
    with pytest.raises(HTTPException) as error:
        module.require_commerce_thor_rpc(req(), token)
    assert error.value.status_code == 503


def test_rpc_routes_mount_narrow_dependency_and_internal_routes_do_not():
    from thor.platform.api import routes_internal
    paths = {route.path: route for route in routes_internal.router.routes}
    for path in ("/internal/platform/analytics/query", "/internal/platform/model/chat"):
        calls = [dependency.call for dependency in paths[path].dependant.dependencies]
        assert routes_internal.verify_commerce_rpc_or_internal in calls
    for path in ("/internal/agent/assertions/verify", "/internal/agent/resolve", "/internal/platform/usage-records"):
        calls = [dependency.call for dependency in paths[path].dependant.dependencies]
        assert routes_internal.verify_agent_connector_or_internal in calls


@pytest.mark.parametrize("field", ["COMMERCE_THOR_ANALYTICS_TOKEN", "COMMERCE_THOR_MODEL_TOKEN"])
def test_runtime_rpc_short_production_or_reused_internal_credential_fails_closed(monkeypatch, field):
    module = credentials()
    path, (_, identity) = next((path, record) for path, record in module.COMMERCE_RPC_CREDENTIALS.items() if record[0] == field)
    request = Request({"type": "http", "method": path[0], "path": path[1],
                       "headers": [(b"x-service-identity", identity.encode())], "query_string": b""})
    for token in ("short", "thor-internal-credential-00000000000001"):
        monkeypatch.setenv("ENV", "production")
        monkeypatch.setenv(field, token)
        with pytest.raises(HTTPException) as error:
            module.require_commerce_thor_rpc(request, token)
        assert error.value.status_code == 503
