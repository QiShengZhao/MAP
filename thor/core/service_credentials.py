"""Thor-owned, env-only credentials for registered cross-app HTTP ingress."""
from __future__ import annotations

import hmac
import os
import re

from fastapi import HTTPException, Request


COMMERCE_CONNECTOR_IDENTITY = "commerce-agent-connector"
COMMERCE_CONNECTOR_ENDPOINTS = frozenset({
    ("POST", "/internal/agent/assertions/verify"),
    ("POST", "/internal/agent/resolve"),
    ("POST", "/internal/platform/usage-records"),
})
COMMERCE_RPC_CREDENTIALS = {
    ("POST", "/internal/platform/analytics/query"): (
        "COMMERCE_THOR_ANALYTICS_TOKEN", "commerce-analytics-connector"),
    ("POST", "/internal/platform/model/chat"): (
        "COMMERCE_THOR_MODEL_TOKEN", "commerce-model-connector"),
}
_CROSS_TOKENS = ("COMMERCE_THOR_CONNECTOR_TOKEN", "COMMERCE_THOR_ANALYTICS_TOKEN",
                 "COMMERCE_THOR_MODEL_TOKEN", "THOR_COMMERCE_SERVICE_TOKEN")
_THOR_IDENTITY = re.compile(r"thor-[a-z0-9][a-z0-9-]{0,63}\Z")


def _env_token(name: str) -> str:
    token = os.environ.get(name, "")
    if (not token or any(char.isspace() or ord(char) < 32 or ord(char) == 127
                         for char in token)
            or (os.environ.get("ENV") == "production" and len(token.encode()) < 32)):
        raise HTTPException(503, f"{name} unavailable")
    return token


def _independent_token(name: str, *other_names: str) -> str:
    token = _env_token(name)
    for other_name in other_names:
        other = os.environ.get(other_name, "")
        if other and hmac.compare_digest(token.encode(), other.encode()):
            raise HTTPException(503, "Service credentials must be independent")
    return token


def _require_unambiguous_headers(request: Request) -> None:
    if any(len(request.headers.getlist(header)) > 1
           for header in ("x-internal-token", "x-service-identity")):
        raise HTTPException(403, "ambiguous service credentials")


def thor_internal_service_headers() -> dict[str, str]:
    return {"X-Internal-Token": _independent_token(
        "INTERNAL_TOKEN", *_CROSS_TOKENS)}


def thor_commerce_service_headers() -> dict[str, str]:
    """Emit the provisioned identity; callers cannot select it with headers."""
    token = _independent_token("THOR_COMMERCE_SERVICE_TOKEN", "INTERNAL_TOKEN",
                               "COMMERCE_INTERNAL_TOKEN", *_CROSS_TOKENS[:-1])
    identity = os.environ.get("THOR_COMMERCE_SERVICE_IDENTITY", "")
    if not _THOR_IDENTITY.fullmatch(identity):
        raise HTTPException(503, "THOR_COMMERCE_SERVICE_IDENTITY unavailable")
    return {"X-Internal-Token": token, "X-Service-Identity": identity}


def require_thor_internal_request(request: Request, token: str) -> None:
    _require_unambiguous_headers(request)
    if "x-service-identity" in request.headers:
        raise HTTPException(403, "cross-app identity is not Thor internal authority")
    expected = thor_internal_service_headers()["X-Internal-Token"]
    if not isinstance(token, str) or not hmac.compare_digest(token.encode(), expected.encode()):
        raise HTTPException(403, "forbidden")


def require_commerce_thor_connector(request: Request, token: str) -> None:
    _require_unambiguous_headers(request)
    expected = _independent_token("COMMERCE_THOR_CONNECTOR_TOKEN", "INTERNAL_TOKEN",
                                  *_CROSS_TOKENS[1:])
    if (request.headers.get("x-service-identity") != COMMERCE_CONNECTOR_IDENTITY
            or not isinstance(token, str)
            or not hmac.compare_digest(token.encode(), expected.encode())
            or (request.method, request.url.path) not in COMMERCE_CONNECTOR_ENDPOINTS):
        raise HTTPException(403, "Commerce connector scope denied")
    request.state.thor_service_identity = COMMERCE_CONNECTOR_IDENTITY


def require_commerce_thor_rpc(request: Request, token: str) -> None:
    _require_unambiguous_headers(request)
    record = COMMERCE_RPC_CREDENTIALS.get((request.method, request.url.path))
    if record is None:
        raise HTTPException(403, "Commerce RPC scope denied")
    field, identity = record
    expected = _independent_token(field, "INTERNAL_TOKEN",
                                  *(name for name in _CROSS_TOKENS if name != field))
    if (request.headers.get("x-service-identity") != identity
            or not isinstance(token, str)
            or not hmac.compare_digest(token.encode(), expected.encode())):
        raise HTTPException(403, "Commerce RPC scope denied")
    request.state.thor_service_identity = identity
