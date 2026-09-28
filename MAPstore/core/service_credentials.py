"""Env-owned Commerce credentials; safe to import without business Settings.

Thor credentials are registered by Commerce, bound to an identity and an
explicit set of capabilities. A credential never authorizes an unlisted route.
"""
from __future__ import annotations

import hmac
import json
import os
import re
from types import MappingProxyType

from fastapi import HTTPException, Request


THOR_SERVICE_SCOPES = frozenset({
    "payment-callback", "outcome", "observation", "notification",
})
THOR_ENDPOINT_SCOPES = MappingProxyType({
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
})
COMMERCE_CONNECTOR_IDENTITY = "commerce-agent-connector"
COMMERCE_THOR_RPC_CREDENTIALS = MappingProxyType({
    ("POST", "/internal/platform/analytics/query"): (
        "COMMERCE_THOR_ANALYTICS_TOKEN", "commerce-analytics-connector"),
    ("POST", "/internal/platform/model/chat"): (
        "COMMERCE_THOR_MODEL_TOKEN", "commerce-model-connector"),
})
_THOR_IDENTITY = re.compile(r"thor-[a-z0-9][a-z0-9-]{0,63}\Z")


def validate_service_token(token: str, *, production: bool) -> None:
    """Reject missing/malformed credentials without including secret values."""
    if (not isinstance(token, str) or not token
            or any(char.isspace() or ord(char) < 32 or ord(char) == 127
                   for char in token)):
        raise ValueError("Service credential is missing or malformed")
    if production and len(token.encode("utf-8")) < 32:
        raise ValueError("Production service credential must be >=32 bytes")


def _env_token(name: str) -> str:
    token = os.environ.get(name, "")
    try:
        validate_service_token(token, production=os.environ.get("ENV") == "production")
    except ValueError as exc:
        raise HTTPException(503, f"{name} unavailable") from exc
    return token


def require_commerce_internal_token(token: str) -> None:
    """Verify only COMMERCE_INTERNAL_TOKEN; no shared-token or Settings fallback."""
    expected = _env_token("COMMERCE_INTERNAL_TOKEN")
    if not isinstance(token, str) or not hmac.compare_digest(
            token.encode("utf-8"), expected.encode("utf-8")):
        raise HTTPException(403, "forbidden")


def commerce_internal_service_headers() -> dict[str, str]:
    return {"X-Internal-Token": _env_token("COMMERCE_INTERNAL_TOKEN")}


def _unique_json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate service credential registry key")
        result[key] = value
    return result


def validate_thor_service_credentials(raw: str, *, internal_token: str = "",
                                      connector_token: str = "",
                                      extra_tokens: tuple[str, ...] = (),
                                      production: bool = False) -> dict:
    """Strict registry schema: {thor-identity: {token: str, scopes: [str]}}."""
    try:
        registry = json.loads(raw, object_pairs_hook=_unique_json_object)
    except (TypeError, ValueError) as exc:
        raise ValueError("COMMERCE_THOR_SERVICE_CREDENTIALS is invalid") from exc
    if not isinstance(registry, dict):
        raise ValueError("COMMERCE_THOR_SERVICE_CREDENTIALS must be an object")
    tokens: set[str] = set()
    for identity, record in registry.items():
        if (not _THOR_IDENTITY.fullmatch(identity)
                or not isinstance(record, dict)
                or set(record) != {"token", "scopes"}):
            raise ValueError("Invalid Thor service credential record")
        token, scopes = record["token"], record["scopes"]
        validate_service_token(token, production=production)
        if (not isinstance(scopes, list) or not scopes
                or any(not isinstance(scope, str) or scope not in THOR_SERVICE_SCOPES
                       for scope in scopes)):
            raise ValueError("Thor credential requires explicit known scopes")
        if token in tokens or any(other and hmac.compare_digest(
                token.encode("utf-8"), other.encode("utf-8"))
                for other in (internal_token, connector_token, *extra_tokens)):
            raise ValueError("Service credentials must be independent")
        tokens.add(token)
    return registry


def require_commerce_service_request(request: Request, token: str) -> None:
    """Authenticate internal calls or narrowly scoped registered Thor ingress."""
    for header in ("x-internal-token", "x-service-identity"):
        if len(request.headers.getlist(header)) > 1:
            raise HTTPException(403, "ambiguous service credentials")
    if "x-service-identity" not in request.headers:
        require_commerce_internal_token(token)
        identity, scope = "commerce-internal", "internal"
    else:
        raw = os.environ.get("COMMERCE_THOR_SERVICE_CREDENTIALS", "")
        if not raw:
            raise HTTPException(503, "Commerce Thor service registry unavailable")
        try:
            registry = validate_thor_service_credentials(
                raw, internal_token=os.environ.get("COMMERCE_INTERNAL_TOKEN", ""),
                connector_token=os.environ.get("COMMERCE_THOR_CONNECTOR_TOKEN", ""),
                extra_tokens=tuple(os.environ.get(name, "") for name in (
                    "COMMERCE_THOR_ANALYTICS_TOKEN", "COMMERCE_THOR_MODEL_TOKEN",
                    "COMMERCE_SIGNAL_TOKEN", "COMMERCE_OUTCOME_TOKEN")),
                production=os.environ.get("ENV") == "production")
        except ValueError as exc:
            raise HTTPException(503, "Commerce Thor service registry invalid") from exc
        identity = request.headers["x-service-identity"]
        record = registry.get(identity)
        if (record is None or not isinstance(token, str)
                or not hmac.compare_digest(token.encode("utf-8"),
                                           record["token"].encode("utf-8"))):
            raise HTTPException(403, "forbidden")
        scope = THOR_ENDPOINT_SCOPES.get((request.method, request.url.path))
        if scope is None or scope not in record["scopes"]:
            raise HTTPException(403, "service credential scope denied")
    request.state.commerce_service_context = True
    request.state.commerce_service_identity = identity
    request.state.commerce_service_scope = scope


def commerce_thor_connector_headers() -> dict[str, str]:
    """Optional outbound connector; carries no Commerce internal credential."""
    token = _env_token("COMMERCE_THOR_CONNECTOR_TOKEN")
    for name in ("COMMERCE_INTERNAL_TOKEN", "INTERNAL_TOKEN",
                 "COMMERCE_THOR_ANALYTICS_TOKEN", "COMMERCE_THOR_MODEL_TOKEN"):
        other = os.environ.get(name, "")
        if other and hmac.compare_digest(token.encode(), other.encode()):
            raise HTTPException(503, "Commerce Thor connector credential must be independent")
    return {"X-Internal-Token": token,
            "X-Service-Identity": COMMERCE_CONNECTOR_IDENTITY}


def commerce_thor_rpc_headers(method: str, path: str) -> dict[str, str]:
    record = COMMERCE_THOR_RPC_CREDENTIALS.get((method.upper(), path))
    if record is None:
        raise HTTPException(403, "Commerce Thor RPC scope denied")
    field, identity = record
    token = _env_token(field)
    for other_name in ("COMMERCE_INTERNAL_TOKEN", "INTERNAL_TOKEN",
                       "COMMERCE_THOR_CONNECTOR_TOKEN", "COMMERCE_THOR_ANALYTICS_TOKEN",
                       "COMMERCE_THOR_MODEL_TOKEN"):
        other = os.environ.get(other_name, "")
        if other_name != field and other and hmac.compare_digest(token.encode(), other.encode()):
            raise HTTPException(503, "Commerce Thor RPC credentials must be independent")
    return {"X-Internal-Token": token, "X-Service-Identity": identity}
