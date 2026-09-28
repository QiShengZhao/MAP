"""Public Commerce ingress; no Thor imports, identity authority, or private proxy."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from datetime import datetime, timezone
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response


app = FastAPI(title="Commerce Gateway", version="1.0.0",
              docs_url=None, redoc_url=None, openapi_url=None)
log = logging.getLogger("commerce.gateway")
_TIMEOUT = httpx.Timeout(8.0, connect=2.0)
_READINESS_TIMEOUT = httpx.Timeout(2.0, connect=0.5)
_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]
_HOP_HEADERS = {"connection", "keep-alive", "proxy-authenticate",
                "proxy-authorization", "te", "trailer", "transfer-encoding", "upgrade"}
_DROP_REQUEST = _HOP_HEADERS | {
    "host", "content-length", "forwarded", "x-forwarded-host", "x-forwarded-for",
    "x-forwarded-proto", "x-forwarded-port", "x-real-ip", "x-original-url",
    "x-rewrite-url", "x-internal-token", "x-platform-tenant-id",
    "x-commerce-service-context",
    "x-service-identity", "x-internal-service", "x-internal-tenant",
    "x-internal-operator", "x-internal-issued-at", "x-internal-nonce",
    "x-internal-signature", "x-internal-amount-cents",
    "x-platform-admin-id", "x-commerce-admin-id", "x-actor-id",
}
_DROP_RESPONSE = _HOP_HEADERS | {"content-length", "content-encoding", "set-cookie"}
_CATALOG_SHOP = (
    "/v1/shop/marketplace", "/v1/shop/categories", "/v1/shop/products",
    "/v1/shop/shops", "/v1/shop/reviews", "/v1/shop/my-reviews",
    "/v1/shop/reviewable", "/v1/shop/collections", "/v1/shop/blog",
    "/v1/shop/newsletter", "/v1/shop/referrals", "/v1/shop/wishlist",
    "/v1/shop/saved-searches", "/v1/shop/images", "/v1/shop/content",
    "/v1/shop/storefront", "/v1/shop/catalog/model", "/v1/shop/ugc",
    "/v1/shop/catalog-admin",
)
_CATALOG_ERP = ("/v1/erp/catalog/model", "/v1/erp/storefront",
                "/v1/erp/ugc", "/v1/erp/content-governance")
_ADMIN_CATALOG_ROOTS = frozenset({
    "products", "variants", "categories", "reviews", "content",
    "content-governance", "purchase-orders", "automation", "fx-rates",
    "data-health", "inventory",
})
_ADMIN_ORDER_ROOTS = frozenset({
    "returns", "shipping-zones", "tax-rules", "payment-channels", "orders",
    "refund-requests", "coupons", "shipments", "payouts",
})
_TENANT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,35}$")


def _management_config() -> tuple[str, str]:
    token = os.environ.get("COMMERCE_INTERNAL_TOKEN", "").strip()
    if not token:
        raise HTTPException(503, "Commerce internal credential unavailable")
    platform_tenant_id = os.environ.get("COMMERCE_PLATFORM_TENANT_ID", "").strip()
    if not _TENANT_ID.fullmatch(platform_tenant_id):
        raise HTTPException(503, "Commerce platform tenant unavailable")
    return token, platform_tenant_id


def _under(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix + "/")


def _upstream_url(name: str) -> str:
    value = os.environ.get(f"COMMERCE_{name}_URL", "").rstrip("/")
    try:
        parsed = urlsplit(value)
        hostname, port = parsed.hostname, parsed.port
    except ValueError:
        raise HTTPException(503, f"{name.lower()} service unavailable") from None
    if (parsed.scheme not in {"http", "https"} or not parsed.netloc
            or not hostname or port == 0 or parsed.username or parsed.password
            or parsed.path or parsed.query
            or parsed.fragment):
        raise HTTPException(503, f"{name.lower()} service unavailable")
    return value


async def _proxy(request: Request, service: str, *, path: str | None = None,
                 extra_headers: dict[str, str] | None = None,
                 allowed_request_headers: frozenset[str] | None = None,
                 params_override: list[tuple[str, str]] | None = None,
                 body_override: bytes | None = None) -> Response:
    base = _upstream_url(service)
    headers = {key: value for key, value in request.headers.items()
               if key.lower() not in _DROP_REQUEST and (
                   allowed_request_headers is None
                   or key.lower() in allowed_request_headers
                   or key.lower().startswith("paypal-"))}
    headers.update(extra_headers or {})
    body = body_override if body_override is not None else await request.body()
    url = base + (path if path is not None else request.url.path)
    params = (params_override if params_override is not None
              else list(request.query_params.multi_items()))
    client = getattr(request.app.state, "upstream_client", None)
    try:
        if client is None:
            async with httpx.AsyncClient(timeout=_TIMEOUT, follow_redirects=False,
                                         trust_env=False) as client:
                upstream = await client.request(request.method, url, params=params,
                                                headers=headers, content=body)
        else:
            upstream = await client.request(request.method, url, params=params,
                                            headers=headers, content=body,
                                            follow_redirects=False)
    except httpx.HTTPError as exc:
        log.warning("%s upstream unavailable: %s", service.lower(), exc)
        raise HTTPException(503, f"{service.lower()} service unavailable") from exc
    response_headers = {key: value for key, value in upstream.headers.items()
                        if key.lower() not in _DROP_RESPONSE}
    response = Response(content=upstream.content, status_code=upstream.status_code,
                        headers=response_headers)
    for cookie in upstream.headers.get_list("set-cookie"):
        response.headers.append("set-cookie", cookie)
    return response


def _admin_owner(path: str) -> str | None:
    suffix = path.removeprefix("/v1/platform/")
    if suffix in {"reviews/audit", "content-governance/audit"}:
        return "CATALOG"
    if suffix == "after-sales/audit":
        return "ORDER"
    parts = suffix.split("/")
    root = parts[0]
    if root == "shop" and len(parts) > 1 and parts[1] in {
            "blog", "newsletter", "referrals"}:
        return "CATALOG"
    if root in _ADMIN_CATALOG_ROOTS:
        return "CATALOG"
    if root in _ADMIN_ORDER_ROOTS:
        # Provider callbacks are signed by Order, not human-admin sessions.
        # They require a separate exact public route during cutover.
        if suffix == "payouts/webhook":
            return None
        return "ORDER"
    if root == "shops" and len(parts) == 3 and parts[2] == "settlement":
        return "ORDER"
    if root == "shops":
        return "CATALOG"
    if root in {"tenants", "users", "self-operated-stores", "identity-audit"}:
        return "IDENTITY"
    if (suffix == "ops/outbox/dead" or re.fullmatch(
            r"ops/outbox/[A-Za-z0-9_-]{1,128}/replay", suffix)):
        return "ERP"
    return None


def _admin_store_operation(path: str, method: str) -> bool:
    """Preserve the old manager/store-account separation during cutover."""
    parts = path.removeprefix("/v1/platform/").split("/")
    root = parts[0]
    if root in {"purchase-orders", "coupons"}:
        return True
    if root == "products" and method != "GET":
        return True
    if root in {"orders", "shipments"} and method != "GET":
        return True
    if root == "returns" and method != "GET":
        return not (method == "POST" and len(parts) == 3
                    and parts[2] in {"approve", "reject", "receive", "refund"})
    if root == "refund-requests" and method != "GET":
        return not (method == "POST" and len(parts) == 3
                    and parts[2] in {"approve", "reject"})
    return False


async def _manager_tenant(request: Request) -> str:
    authorization = request.headers.get("authorization", "")
    if not authorization.startswith("Bearer ") or not authorization[7:].strip():
        raise HTTPException(401, "Commerce manager token required")
    client = getattr(request.app.state, "upstream_client", None)
    url = _upstream_url("IDENTITY") + "/v1/auth/validate"
    try:
        if client is None:
            async with httpx.AsyncClient(timeout=_READINESS_TIMEOUT,
                                         trust_env=False,
                                         follow_redirects=False) as client:
                response = await client.get(
                    url, headers={"authorization": authorization})
        else:
            response = await client.get(
                url, headers={"authorization": authorization},
                timeout=_READINESS_TIMEOUT, follow_redirects=False)
    except httpx.HTTPError as exc:
        raise HTTPException(503, "Commerce identity unavailable") from exc
    if response.status_code in {401, 403}:
        raise HTTPException(response.status_code, "Commerce identity rejected token")
    if response.status_code != 200:
        raise HTTPException(503, "Commerce identity unavailable")
    try:
        identity = response.json()
    except ValueError as exc:
        raise HTTPException(503, "Commerce identity response invalid") from exc
    if not isinstance(identity, dict) or not isinstance(
            identity.get("tenant_id"), str) or not identity["tenant_id"].strip():
        raise HTTPException(503, "Commerce identity response invalid")
    if (identity.get("commerce_admin") is not True
            or identity.get("account_type") != "platform_manager"
            or identity.get("actor_kind") != "user"):
        raise HTTPException(403, "Commerce manager authority required")
    return identity["tenant_id"]


@app.get("/healthz")
async def healthz():
    return {"ok": True}


@app.get("/readyz")
async def readyz(request: Request):
    _management_config()
    urls = [_upstream_url(service) + "/readyz" for service in
            ("IDENTITY", "CATALOG", "ORDER", "SUPPORT", "ERP")]

    async def probe(client: httpx.AsyncClient, url: str) -> bool:
        try:
            response = await client.get(url, timeout=_READINESS_TIMEOUT,
                                        follow_redirects=False)
        except httpx.HTTPError:
            return False
        return response.status_code == 200

    client = getattr(request.app.state, "upstream_client", None)
    if client is None:
        async with httpx.AsyncClient(trust_env=False) as client:
            states = await asyncio.gather(*(probe(client, url) for url in urls))
    else:
        states = await asyncio.gather(*(probe(client, url) for url in urls))
    if not all(states):
        raise HTTPException(503, "commerce upstream unavailable")
    return {"ok": True}


@app.get("/", include_in_schema=False)
@app.head("/", include_in_schema=False)
async def root():
    return RedirectResponse("/store/")


@app.api_route("/v1/auth", methods=_METHODS, include_in_schema=False)
@app.api_route("/v1/auth/{rest:path}", methods=_METHODS, include_in_schema=False)
async def identity_proxy(request: Request, rest: str = ""):
    del rest
    return await _proxy(request, "IDENTITY")


@app.get("/sitemap.xml", include_in_schema=False)
@app.get("/llms.txt", include_in_schema=False)
@app.get("/robots.txt", include_in_schema=False)
@app.head("/robots.txt", include_in_schema=False)
@app.get("/products", include_in_schema=False)
@app.get("/product/{product_id}", include_in_schema=False)
@app.get("/shop/{slug}", include_in_schema=False)
@app.get("/category/{slug}", include_in_schema=False)
@app.get("/guides/{category_slug}", include_in_schema=False)
@app.api_route("/store", methods=["GET", "HEAD"], include_in_schema=False)
@app.api_route("/store/{rest:path}", methods=["GET", "HEAD"], include_in_schema=False)
async def catalog_public_proxy(request: Request, product_id: str = "",
                               slug: str = "", category_slug: str = "",
                               rest: str = ""):
    del product_id, slug, category_slug, rest
    return await _proxy(request, "CATALOG")


@app.api_route("/erp", methods=["GET", "HEAD"], include_in_schema=False)
@app.api_route("/erp/{rest:path}", methods=["GET", "HEAD"], include_in_schema=False)
async def erp_public_proxy(request: Request, rest: str = ""):
    del rest
    return await _proxy(request, "ERP")


@app.api_route("/v1/shop", methods=_METHODS, include_in_schema=False)
@app.api_route("/v1/shop/{rest:path}", methods=_METHODS, include_in_schema=False)
async def shop_proxy(request: Request, rest: str = ""):
    del rest
    path = request.url.path
    if _under(path, "/v1/shop/contact"):
        service = "SUPPORT"
    elif any(_under(path, prefix) for prefix in _CATALOG_SHOP):
        service = "CATALOG"
    else:
        service = "ORDER"
    return await _proxy(request, service)


@app.api_route("/v1/support", methods=_METHODS, include_in_schema=False)
@app.api_route("/v1/support/{rest:path}", methods=_METHODS, include_in_schema=False)
async def support_proxy(request: Request, rest: str = ""):
    del rest
    return await _proxy(request, "SUPPORT")


@app.api_route("/v1/erp", methods=_METHODS, include_in_schema=False)
@app.api_route("/v1/erp/{rest:path}", methods=_METHODS, include_in_schema=False)
async def erp_proxy(request: Request, rest: str = ""):
    del rest
    path = request.url.path
    service = "CATALOG" if any(_under(path, p) for p in _CATALOG_ERP) else "ERP"
    return await _proxy(request, service)


@app.api_route("/v1/merchant", methods=_METHODS, include_in_schema=False)
@app.api_route("/v1/merchant/{rest:path}", methods=_METHODS, include_in_schema=False)
async def merchant_proxy(request: Request, rest: str = ""):
    del rest
    return await _proxy(request, "ERP")


@app.api_route("/v1/platform/storefront", methods=_METHODS, include_in_schema=False)
@app.api_route("/v1/platform/storefront/{rest:path}", methods=_METHODS,
               include_in_schema=False)
async def storefront_proxy(request: Request, rest: str = ""):
    del rest
    return await _proxy(request, "CATALOG")


@app.post("/v1/platform/payouts/webhook", include_in_schema=False)
async def payout_provider_webhook_proxy(request: Request):
    """The Order authority verifies the provider signature on original bytes."""
    token = os.environ.get("COMMERCE_INTERNAL_TOKEN", "").strip()
    if not token:
        raise HTTPException(503, "Commerce internal credential unavailable")
    return await _proxy(
        request, "ORDER", path="/internal/platform-admin/payouts/webhook",
        extra_headers={"x-internal-token": token},
        allowed_request_headers=frozenset({
            "content-type", "stripe-signature", "x-signature-sha256",
            "x-webhook-signature", "x-payout-provider", "signature",
        }))


@app.get("/v1/platform/audit", include_in_schema=False)
async def durable_management_audit(request: Request):
    """A bounded feed assembled from immutable facts in each owning service."""
    allowed = {"tenant_id", "limit", "actor_id", "action", "request_id", "before"}
    pairs = list(request.query_params.multi_items())
    if (any(key not in allowed for key, _ in pairs)
            or len({key for key, _ in pairs}) != len(pairs)):
        raise HTTPException(422, "invalid audit filters")
    tenant_id = request.query_params.get("tenant_id", "")
    raw_limit = request.query_params.get("limit", "50")
    if (not _TENANT_ID.fullmatch(tenant_id) or not re.fullmatch(r"[0-9]{1,3}", raw_limit)
            or not 1 <= int(raw_limit) <= 200):
        raise HTTPException(422, "explicit audit tenant and bounded limit required")
    for field, width in (("actor_id", 36), ("action", 128), ("request_id", 128)):
        value = request.query_params.get(field, "")
        if value and (len(value) > width or not re.fullmatch(r"[A-Za-z0-9_.:-]+", value)):
            raise HTTPException(422, "invalid audit filter")
    if "before" in request.query_params:
        try:
            datetime.fromisoformat(request.query_params["before"].replace("Z", "+00:00"))
        except ValueError:
            raise HTTPException(422, "invalid audit timestamp") from None
    token, _ = _management_config()
    await _manager_tenant(request)
    request_headers = frozenset({"authorization", "x-request-id", "x-correlation-id"})
    results = await asyncio.gather(*(_proxy(
        request, owner, path="/internal/management-audits",
        extra_headers={"x-internal-token": token}, allowed_request_headers=request_headers,
        params_override=pairs if "limit" in request.query_params else pairs + [("limit", raw_limit)],
        body_override=b"") for owner in ("CATALOG", "ORDER")))
    events = []
    for owner, response in zip(("catalog", "order"), results):
        if response.status_code != 200:
            if response.status_code in {401, 403, 422}:
                return response
            raise HTTPException(503, f"{owner} durable audit unavailable")
        try:
            payload = json.loads(response.body)
            rows = payload["events"]
            if (payload["owner"] != owner or payload["tenant_id"] != tenant_id
                    or not isinstance(rows, list) or len(rows) > int(raw_limit)):
                raise ValueError("owner scope mismatch")
            for row in rows:
                if (not isinstance(row, dict) or row["tenant_id"] != tenant_id
                        or row["target_owner"] != owner or not isinstance(row["id"], str)):
                    raise ValueError("event scope mismatch")
                created = datetime.fromisoformat(row["created_at"].replace("Z", "+00:00"))
                # Owners persist naive UTC. Normalize DTO ordering consistently.
                if created.tzinfo is None:
                    created = created.replace(tzinfo=timezone.utc)
                events.append((created.timestamp(), row["id"], row))
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            raise HTTPException(503, "Commerce durable audit response invalid") from exc
    events.sort(key=lambda entry: (entry[0], entry[1]), reverse=True)
    return {"tenant_id": tenant_id, "events": [row for _, _, row in events[:int(raw_limit)]]}


@app.api_route("/v1/platform/{rest:path}", methods=_METHODS,
               include_in_schema=False)
async def platform_management_proxy(request: Request, rest: str):
    del rest
    # Never hand an encoded or traversal-bearing public path to HTTPX: it
    # canonicalizes dot segments after we prepend /internal/platform-admin,
    # which would otherwise let the gateway's service token reach unrelated
    # Order internal endpoints (including payment confirmation).
    raw_path = request.scope.get("raw_path", b"")
    path_parts = request.url.path.split("/")
    if (b"%" in raw_path or any(part in {"", ".", ".."} for part in path_parts[1:])
            or "\\" in request.url.path):
        raise HTTPException(404, "not found")
    owner = _admin_owner(request.url.path)
    if owner is None:
        raise HTTPException(404, "not found")
    token, platform_tenant_id = _management_config()
    await _manager_tenant(request)
    if _admin_store_operation(request.url.path, request.method):
        raise HTTPException(403, "store operations require a dedicated store account")
    suffix = request.url.path.removeprefix("/v1/platform")
    if owner == "IDENTITY":
        # Identity checks the original Commerce JWT itself, never service-token
        # impersonation. This route does not authorize its /internal owner API.
        return await _proxy(request, "IDENTITY")
    if owner == "ERP":
        if suffix == "/ops/outbox/dead" and request.method == "GET":
            limit = request.query_params.get("limit", "100")
            return await _proxy(
                request, "ERP", path="/internal/erp/events/dead",
                params_override=[("tenant_id", platform_tenant_id),
                                 ("limit", limit)],
                extra_headers={"x-internal-token": token})
        match = re.fullmatch(
            r"/ops/outbox/([A-Za-z0-9_-]{1,128})/replay", suffix)
        if match and request.method == "POST":
            return await _proxy(
                request, "ERP",
                path=f"/internal/erp/events/dead/{match[1]}/replay",
                params_override=[],
                body_override=json.dumps(
                    {"tenant_id": platform_tenant_id},
                    separators=(",", ":")).encode(),
                extra_headers={"x-internal-token": token,
                               "content-type": "application/json"})
        raise HTTPException(404, "not found")
    params = list(request.query_params.multi_items())
    if suffix in {"/reviews/audit", "/content-governance/audit", "/after-sales/audit"}:
        if "tenant_id" not in request.query_params:
            params.append(("tenant_id", platform_tenant_id))
    return await _proxy(
        request, owner, path="/internal/platform-admin" + suffix,
        params_override=params,
        extra_headers={"x-internal-token": token,
                       "x-platform-tenant-id": platform_tenant_id})
