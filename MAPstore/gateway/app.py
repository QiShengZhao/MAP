"""Public Commerce ingress; no Thor imports, identity authority, or private proxy."""

from __future__ import annotations

import asyncio
import logging
import os
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse, Response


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
    "x-rewrite-url",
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


async def _proxy(request: Request, service: str) -> Response:
    base = _upstream_url(service)
    headers = {key: value for key, value in request.headers.items()
               if key.lower() not in _DROP_REQUEST}
    body = await request.body()
    url = base + request.url.path
    params = list(request.query_params.multi_items())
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


@app.get("/healthz")
async def healthz():
    return {"ok": True}


@app.get("/readyz")
async def readyz(request: Request):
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
