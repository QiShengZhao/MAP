"""Pure HTTP gateway for MAPstore public routes.

The platform process owns no shop router or shop database session.  Ingress
normally sends these paths straight to their service; this gateway provides
the same boundary for Compose and direct platform access.  ``/internal/*`` is
intentionally absent.
"""
from __future__ import annotations

import logging

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from thor_platform.config import settings
from thor.platform.infra.trace import get_trace_id
from thor_platform.observability.http_contract import error_response


router = APIRouter(tags=["store-gateway"])
log = logging.getLogger("api.store.gateway")
_TIMEOUT = httpx.Timeout(8.0, connect=2.0)
_HOP_BY_HOP = {"connection", "keep-alive", "proxy-authenticate",
               "proxy-authorization", "te", "trailer", "transfer-encoding",
               "upgrade"}
_DROP_REQUEST_HEADERS = _HOP_BY_HOP | {"host", "content-length"}
_DROP_RESPONSE_HEADERS = _HOP_BY_HOP | {"content-length", "content-encoding",
                                        "set-cookie"}
_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]

# Catalog owns the read/catalog/UGC surface.  Everything else under
# /v1/shop belongs to Order, except the contact form owned by Support.
_CATALOG_SHOP_PREFIXES = (
    "/v1/shop/marketplace", "/v1/shop/categories", "/v1/shop/products", "/v1/shop/shops",
    "/v1/shop/reviews", "/v1/shop/my-reviews", "/v1/shop/reviewable",
    "/v1/shop/collections", "/v1/shop/blog", "/v1/shop/newsletter",
    "/v1/shop/referrals", "/v1/shop/wishlist", "/v1/shop/saved-searches",
    "/v1/shop/images",
    "/v1/shop/content", "/v1/shop/storefront", "/v1/shop/catalog/model",
    "/v1/shop/ugc", "/v1/shop/catalog-admin",
)
_CATALOG_ERP_PREFIXES = ("/v1/erp/catalog/model", "/v1/erp/storefront",
                         "/v1/erp/ugc", "/v1/erp/content-governance")


def _under(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix + "/")


async def _service_request(request: Request, setting_name: str,
                           service_name: str) -> httpx.Response:
    base = (getattr(settings, setting_name, "") or "").rstrip("/")
    if not base:
        raise HTTPException(503, f"{service_name} service unavailable")
    headers = {name: value for name, value in request.headers.items()
               if name.lower() not in _DROP_REQUEST_HEADERS}
    headers["X-Request-Id"] = get_trace_id()
    body = await request.body()
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            return await client.request(
                request.method, f"{base}{request.url.path}",
                params=list(request.query_params.multi_items()), headers=headers,
                content=body, follow_redirects=False)
    except httpx.HTTPError as exc:
        log.error("%s gateway failed: %s", service_name, exc)
        raise HTTPException(503, f"{service_name} service unavailable") from exc


async def _proxy(request: Request, setting_name: str,
                 service_name: str) -> Response:
    upstream = await _service_request(request, setting_name, service_name)
    if upstream.status_code >= 400:
        try:
            payload = upstream.json()
        except ValueError:
            payload = upstream.text
        if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
            headers = {name: value for name, value in upstream.headers.items()
                       if name.lower() not in _DROP_RESPONSE_HEADERS}
            response = Response(content=upstream.content,
                                status_code=upstream.status_code,
                                headers=headers)
            for cookie in upstream.headers.get_list("set-cookie"):
                response.headers.append("set-cookie", cookie)
            return response
        detail = payload.get("detail", payload) if isinstance(payload, dict) else payload
        return error_response(upstream.status_code, detail, get_trace_id())
    headers = {name: value for name, value in upstream.headers.items()
               if name.lower() not in _DROP_RESPONSE_HEADERS}
    response = Response(content=upstream.content,
                        status_code=upstream.status_code, headers=headers)
    for cookie in upstream.headers.get_list("set-cookie"):
        response.headers.append("set-cookie", cookie)
    return response


@router.get("/sitemap.xml", include_in_schema=False)
@router.get("/llms.txt", include_in_schema=False)
@router.get("/products", include_in_schema=False)
@router.get("/product/{product_id}", include_in_schema=False)
@router.get("/shop/{slug}", include_in_schema=False)
@router.get("/category/{slug}", include_in_schema=False)
@router.get("/guides/{category_slug}", include_in_schema=False)
@router.api_route("/store", methods=["GET", "HEAD"], include_in_schema=False)
@router.api_route("/store/", methods=["GET", "HEAD"], include_in_schema=False)
@router.api_route("/store/{rest:path}", methods=["GET", "HEAD"],
                  include_in_schema=False)
async def catalog_public_gateway(request: Request, product_id: str = "",
                                 slug: str = "", category_slug: str = "",
                                 rest: str = "") -> Response:
    del product_id, slug, category_slug, rest
    return await _proxy(request, "CATALOG_SERVICE_URL", "catalog")


@router.api_route("/v1/shop", methods=_METHODS, include_in_schema=False)
@router.api_route("/v1/shop/{rest:path}", methods=_METHODS,
                  include_in_schema=False)
async def shop_gateway(request: Request, rest: str = "") -> Response:
    del rest
    path = request.url.path
    if _under(path, "/v1/shop/contact"):
        return await _proxy(request, "SUPPORT_SERVICE_URL", "support")
    if any(_under(path, prefix) for prefix in _CATALOG_SHOP_PREFIXES):
        return await _proxy(request, "CATALOG_SERVICE_URL", "catalog")
    return await _proxy(request, "ORDER_SERVICE_URL", "order")


@router.api_route("/v1/support", methods=_METHODS, include_in_schema=False)
@router.api_route("/v1/support/{rest:path}", methods=_METHODS,
                  include_in_schema=False)
async def support_gateway(request: Request, rest: str = "") -> Response:
    del rest
    return await _proxy(request, "SUPPORT_SERVICE_URL", "support")


@router.api_route("/v1/erp", methods=_METHODS, include_in_schema=False)
@router.api_route("/v1/erp/{rest:path}", methods=_METHODS,
                  include_in_schema=False)
async def erp_gateway(request: Request, rest: str = "") -> Response:
    del rest
    path = request.url.path
    if any(_under(path, prefix) for prefix in _CATALOG_ERP_PREFIXES):
        return await _proxy(request, "CATALOG_SERVICE_URL", "catalog")
    return await _proxy(request, "ERP_SERVICE_URL", "erp")


@router.api_route("/v1/merchant", methods=_METHODS, include_in_schema=False)
@router.api_route("/v1/merchant/{rest:path}", methods=_METHODS,
                  include_in_schema=False)
async def merchant_gateway(request: Request, rest: str = "") -> Response:
    del rest
    return await _proxy(request, "ERP_SERVICE_URL", "erp")


@router.api_route("/v1/platform/storefront", methods=_METHODS, include_in_schema=False)
@router.api_route("/v1/platform/storefront/{rest:path}", methods=_METHODS,
                  include_in_schema=False)
async def platform_storefront_gateway(request: Request, rest: str = "") -> Response:
    """Keep platform storefront authorization in its Catalog-owned API."""
    del rest
    return await _proxy(request, "CATALOG_SERVICE_URL", "catalog")
