"""Commerce service credentials are env-owned and bound to narrow identities."""
from __future__ import annotations

import ast
import importlib
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.testclient import TestClient


ROOT = Path(__file__).resolve().parents[2]
INTERNAL = "commerce-internal-credential-000000000001"
OBSERVER = "thor-observer-credential-000000000000001"
CALLBACK = "thor-callback-credential-000000000000001"
OUTCOME = "thor-outcome-credential-0000000000000001"
NOTIFICATION = "thor-notification-credential-00000000001"
SCOPES = {
    "thor-observer": {"token": OBSERVER, "scopes": ["observation"]},
    "thor-callback": {"token": CALLBACK, "scopes": ["payment-callback"]},
    "thor-outcome": {"token": OUTCOME, "scopes": ["outcome"]},
    "thor-notification": {"token": NOTIFICATION, "scopes": ["notification"]},
}
VERIFIERS = (
    "shop_catalog/internal_api.py",
    "shop_catalog/platform_admin_api.py",
    "shop_catalog/content_products_api.py",
    "shop_order/internal_api.py",
    "shop_order/erp_internal_api.py",
    "shop_order/platform_admin_api.py",
    "shop_support/internal_api.py",
    "shop_erp/customer_internal_api.py",
    "shop_erp/events_internal_api.py",
    "shop_erp/storefront_internal_api.py",
    "shop_erp/inventory_internal_api.py",
    "shop_erp/notifications_internal_api.py",
    "shop_erp/marketing_api.py",
)
ENDPOINT_SCOPES = {
    ("POST", "/internal/orders/webhook-events/claim"): "payment-callback",
    ("POST", "/internal/orders/payment/confirm"): "payment-callback",
    ("POST", "/internal/orders/payment/refund"): "payment-callback",
    ("POST", "/internal/orders/payment/dispute"): "payment-callback",
    ("POST", "/internal/orders/payment/stripe-webhook"): "payment-callback",
    ("POST", "/internal/platform-admin/payouts/webhook"): "payment-callback",
    ("POST", "/internal/erp/events/price-changed"): "outcome",
    ("POST", "/internal/erp/events/audit"): "outcome",
    ("POST", "/internal/erp/notifications/enqueue"): "notification",
    ("GET", "/internal/catalog/decision-context"): "observation",
    ("GET", "/internal/catalog/signals/published-events"): "observation",
    ("GET", "/internal/erp/events/audit"): "observation",
    ("GET", "/internal/erp/events/dead"): "observation",
    ("GET", "/internal/platform-admin/overview"): "observation",
}


@pytest.fixture(autouse=True)
def credentials_environment(monkeypatch):
    monkeypatch.setenv("ENV", "test")
    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", INTERNAL)
    monkeypatch.setenv("COMMERCE_THOR_SERVICE_CREDENTIALS", json.dumps(SCOPES))
    monkeypatch.setenv("INTERNAL_TOKEN", "legacy-thor-credential")


def credentials():
    name = "MAPstore.core.service_credentials"
    assert importlib.util.find_spec(name) is not None, "Commerce must own pure service credential verification"
    return importlib.import_module(name)


def request(method="GET", path="/internal/catalog/decision-context", *,
            token=OBSERVER, identity="thor-observer", extra=()):
    headers = [(b"x-internal-token", token.encode())]
    if identity is not None:
        headers.append((b"x-service-identity", identity.encode()))
    return Request({"type": "http", "method": method, "path": path,
                    "headers": headers + list(extra), "query_string": b""})


def denied(status, call, *args):
    with pytest.raises(HTTPException) as error:
        call(*args)
    assert error.value.status_code == status


def test_internal_token_is_pure_and_app_owned(monkeypatch):
    module = credentials()
    module.require_commerce_internal_token(INTERNAL)
    denied(403, module.require_commerce_internal_token, "legacy-thor-credential")
    denied(403, module.require_commerce_internal_token, OBSERVER)
    denied(403, module.require_commerce_internal_token, "")
    monkeypatch.delenv("COMMERCE_INTERNAL_TOKEN")
    denied(503, module.require_commerce_internal_token, "legacy-thor-credential")


def test_internal_token_rotation_and_revocation_take_effect_without_reimport(monkeypatch):
    module = credentials()
    replacement = INTERNAL + "-rotated"
    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", replacement)
    denied(403, module.require_commerce_internal_token, INTERNAL)
    module.require_commerce_internal_token(replacement)
    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", "")
    denied(503, module.require_commerce_internal_token, replacement)


def test_constant_time_comparison_uses_utf8_bytes(monkeypatch):
    module = credentials()
    real_compare = module.hmac.compare_digest
    calls = []

    def compare(left, right):
        calls.append((left, right))
        return real_compare(left, right)

    monkeypatch.setattr(module.hmac, "compare_digest", compare)
    module.require_commerce_internal_token(INTERNAL)
    assert (INTERNAL.encode(), INTERNAL.encode()) in calls


@pytest.mark.parametrize("token,valid", [("x" * 31, False), ("x" * 32, True), ("界" * 11, True)])
def test_production_minimum_is_32_bytes(monkeypatch, token, valid):
    module = credentials()
    monkeypatch.setenv("ENV", "production")
    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", token)
    if valid:
        module.require_commerce_internal_token(token)
    else:
        denied(503, module.require_commerce_internal_token, token)


def test_import_does_not_load_business_settings():
    credentials()
    result = subprocess.run(
        [sys.executable, "-c", "from MAPstore.core.service_credentials import require_commerce_internal_token; import sys; assert 'MAPstore.core.config' not in sys.modules; assert not any(n == 'thor' or n.startswith('thor.') for n in sys.modules)"],
        cwd=ROOT, text=True, capture_output=True, check=False)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("endpoint,scope", ENDPOINT_SCOPES.items())
def test_thor_access_requires_identity_bound_token_and_endpoint_scope(endpoint, scope):
    module = credentials()
    identity, record = next((identity, record) for identity, record in SCOPES.items()
                            if scope in record["scopes"])
    req = request(*endpoint, token=record["token"], identity=identity)
    module.require_commerce_service_request(req, record["token"])
    assert req.state.commerce_service_context is True
    assert req.state.commerce_service_identity == identity
    assert req.state.commerce_service_scope == scope


@pytest.mark.parametrize("path", ["/internal/erp/events/decision-settled", "/internal/erp/events/signals/observations/v1"])
def test_registered_signal_and_outcome_routes_are_not_generic_thor_token_scopes(path):
    req = request("POST", path, token=OUTCOME, identity="thor-outcome")
    denied(403, credentials().require_commerce_service_request, req, OUTCOME)


@pytest.mark.parametrize("field", ["COMMERCE_THOR_ANALYTICS_TOKEN", "COMMERCE_THOR_MODEL_TOKEN"])
def test_inbound_thor_grant_cannot_reuse_an_outbound_rpc_credential(monkeypatch, field):
    monkeypatch.setenv(field, OBSERVER)
    denied(503, credentials().require_commerce_service_request, request(), OBSERVER)


@pytest.mark.parametrize("identity,token", [
    ("thor-observer", CALLBACK), ("thor-callback", OBSERVER),
    ("thor-observer", INTERNAL), ("unregistered-app", INTERNAL),
    ("thor-observer", "wrong"), (None, OBSERVER), ("", INTERNAL),
])
def test_spoofed_or_missing_service_identity_is_rejected(identity, token):
    denied(403, credentials().require_commerce_service_request,
           request(identity=identity, token=token), token)


@pytest.mark.parametrize("method,path", [
    ("POST", "/internal/catalog/decision-context"),
    ("GET", "/internal/orders/payment/confirm"),
    ("POST", "/internal/erp/events/dead/e1/replay"),
    ("POST", "/internal/catalog/products/create"),
    ("POST", "/internal/catalog/stock/adjust"),
    ("POST", "/internal/orders/maintenance/cancel-unpaid"),
    ("POST", "/internal/platform-admin/payouts"),
    ("GET", "/internal/erp/customers/member-tier"),
    ("GET", "/internal/catalog/decision-context/"),
    ("GET", "/internal/catalog/decision-context/../products"),
])
def test_thor_credential_has_no_arbitrary_internal_authority(method, path):
    for identity, record in SCOPES.items():
        denied(403, credentials().require_commerce_service_request,
               request(method, path, identity=identity, token=record["token"]),
               record["token"])


def test_valid_token_cannot_escalate_from_observation_to_callback():
    denied(403, credentials().require_commerce_service_request,
           request("POST", "/internal/orders/payment/confirm"), OBSERVER)


@pytest.mark.parametrize("header,value", [
    (b"x-service-identity", b"thor-callback"),
    (b"x-internal-token", CALLBACK.encode()),
])
def test_duplicate_authentication_headers_are_rejected(header, value):
    denied(403, credentials().require_commerce_service_request,
           request(extra=[(header, value)]), OBSERVER)


def test_registry_is_independent_and_can_be_revoked_without_restart(monkeypatch):
    module = credentials()
    monkeypatch.delenv("COMMERCE_INTERNAL_TOKEN")
    module.require_commerce_service_request(request(), OBSERVER)
    monkeypatch.setenv("COMMERCE_THOR_SERVICE_CREDENTIALS", "{}")
    denied(403, module.require_commerce_service_request, request(), OBSERVER)
    monkeypatch.delenv("COMMERCE_THOR_SERVICE_CREDENTIALS")
    denied(503, module.require_commerce_service_request, request(), OBSERVER)


@pytest.mark.parametrize("registry", [
    "not-json", "[]", '{"thor-observer":{"token":"secret","scopes":["*"]}}',
    json.dumps({"thor-observer": {"token": INTERNAL, "scopes": ["observation"]}}),
    json.dumps({"thor-observer": SCOPES["thor-observer"],
                "thor-other": SCOPES["thor-observer"]}),
    '{"thor-observer":{"token":"one","scopes":["observation"]},"thor-observer":{"token":"two","scopes":["outcome"]}}',
])
def test_invalid_or_reused_registry_credentials_fail_closed(monkeypatch, registry):
    monkeypatch.setenv("COMMERCE_THOR_SERVICE_CREDENTIALS", registry)
    denied(503, credentials().require_commerce_service_request, request(), OBSERVER)


def test_production_rejects_short_thor_registry_token(monkeypatch):
    monkeypatch.setenv("ENV", "production")
    monkeypatch.setenv("COMMERCE_THOR_SERVICE_CREDENTIALS", json.dumps({
        "thor-observer": {"token": "short", "scopes": ["observation"]}}))
    denied(503, credentials().require_commerce_service_request,
           request(token="short"), "short")


@pytest.mark.parametrize("relative_path", VERIFIERS)
def test_each_existing_verifier_uses_owned_token_and_rejects_spoof_headers(relative_path, monkeypatch):
    # Execute only the real dependency function: business imports/DB factories
    # and handlers stay outside this authentication-only regression suite.
    tree = ast.parse((ROOT / "MAPstore/services" / relative_path).read_text())
    verifier = next(node for node in tree.body
                    if isinstance(node, ast.FunctionDef) and node.name == "verify_internal")
    namespace = {"Request": Request, "Header": Header,
                 "HTTPException": HTTPException,
                 "settings": type("LegacySettings", (), {"INTERNAL_TOKEN": "legacy-thor-credential"})()}
    exec(compile(ast.Module(body=[verifier], type_ignores=[]), relative_path, "exec"), namespace)
    app = FastAPI()

    @app.get("/internal/unregistered", dependencies=[Depends(namespace["verify_internal"])])
    def handler(request: Request):
        return {"authenticated": request.state.commerce_service_context}

    with TestClient(app) as client:
        assert client.get("/internal/unregistered", headers={"X-Internal-Token": INTERNAL}).status_code == 200
        assert client.get("/internal/unregistered", headers={"X-Internal-Token": "legacy-thor-credential"}).status_code == 403
        assert client.get("/internal/unregistered", headers={"X-Internal-Token": INTERNAL, "X-Service-Identity": "thor-observer"}).status_code == 403
        assert client.get("/internal/unregistered").status_code == 403
        monkeypatch.delenv("COMMERCE_INTERNAL_TOKEN")
        assert client.get("/internal/unregistered", headers={"X-Internal-Token": INTERNAL}).status_code == 503


def test_commerce_settings_uses_no_generic_internal_token_fallback(monkeypatch):
    from MAPstore.core.config import CommerceSettings
    monkeypatch.delenv("COMMERCE_INTERNAL_TOKEN")
    settings = CommerceSettings(_env_file=None)
    assert getattr(settings, "COMMERCE_INTERNAL_TOKEN", None) == ""
    assert settings.INTERNAL_TOKEN == ""  # compatibility name for remaining in-app signers only


def production_settings(**overrides):
    from MAPstore.core.config import CommerceSettings
    values = {"_env_file": None, "ENV": "production", "SERVICE_ROLE": "shop-support",
              "COMMERCE_INTERNAL_TOKEN": INTERNAL,
              "COMMERCE_JWT_KEYS": {"commerce-1": "commerce-jwt-test-credential-000000000001"},
              "COMMERCE_JWT_ACTIVE_KID": "commerce-1",
              "CORS_ORIGINS": ["https://commerce.test"], "TRUSTED_HOSTS": ["commerce.test"],
              "SECURE_COOKIES": True}
    values.update(overrides)
    return CommerceSettings(**values)


@pytest.mark.parametrize("values", [
    {"COMMERCE_INTERNAL_TOKEN": "x" * 31},
    {"COMMERCE_INTERNAL_TOKEN": " " * 32},
    {"COMMERCE_THOR_CONNECTOR_TOKEN": "x" * 31},
    {"COMMERCE_THOR_CONNECTOR_TOKEN": INTERNAL},
    {"COMMERCE_THOR_CONNECTOR_TOKEN": OBSERVER},
])
def test_production_settings_reject_missing_malformed_or_shared_credentials(values):
    with pytest.raises((RuntimeError, ValueError)):
        production_settings(**values)


def test_production_settings_need_no_generic_thor_internal_credential(monkeypatch):
    monkeypatch.delenv("INTERNAL_TOKEN")
    configured = production_settings()
    assert configured.COMMERCE_INTERNAL_TOKEN == INTERNAL
    assert configured.INTERNAL_TOKEN == INTERNAL


def test_nacos_cannot_replace_env_owned_commerce_credentials(monkeypatch):
    from MAPstore.core.config import CommerceSettings, load_nacos_overrides

    class Nacos:
        def __init__(self, **kwargs):
            pass

        def get_config_json(self, *args):
            return {"COMMERCE_INTERNAL_TOKEN": "override",
                    "COMMERCE_THOR_SERVICE_CREDENTIALS": "{}",
                    "COMMERCE_THOR_CONNECTOR_TOKEN": "override",
                    "ERP_AI_MODEL": "valid-runtime-value"}

        def close(self):
            pass

    monkeypatch.setattr("MAPstore.core.nacos_client.NacosClient", Nacos)
    base = CommerceSettings(_env_file=None, NACOS_ENABLED=True)
    assert load_nacos_overrides(base) == {"ERP_AI_MODEL": "valid-runtime-value"}


def test_registry_cannot_reuse_reverse_connector_credential(monkeypatch):
    monkeypatch.setenv("COMMERCE_THOR_CONNECTOR_TOKEN", OBSERVER)
    denied(503, credentials().require_commerce_service_request, request(), OBSERVER)
