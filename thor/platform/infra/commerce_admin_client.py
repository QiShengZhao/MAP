"""Fail-closed transport for the platform commerce administration facade.

The platform process owns authentication and URL compatibility only.  It must
never open a Catalog/Order/ERP database session or import one of those
services' implementation modules.  Domain services expose the canonical
``/internal/platform-admin`` surface and this client preserves the upstream
status, media type and body (CSV exports and image uploads included).
"""
from __future__ import annotations

import logging

import httpx
from fastapi import HTTPException, Request
from starlette.responses import Response

from thor.core.config import settings
from thor.core.service_credentials import thor_commerce_service_headers


log = logging.getLogger("infra.commerce_admin_client")
_TIMEOUT = httpx.Timeout(15.0, connect=2.0)


class CommerceAdminClient:
    def __init__(self, service: str, setting_name: str):
        self.service = service
        self.setting_name = setting_name

    @property
    def base_url(self) -> str:
        return (getattr(settings, self.setting_name, "") or "").rstrip("/")

    async def forward(self, request: Request, *, platform_tenant_id: str) -> Response:
        """Forward one authenticated admin request to its owning service.

        There is deliberately no local implementation fallback.  A missing
        service URL or an unavailable service is an explicit 503 so a platform
        database can never silently become the commerce source of truth again.
        """
        if not self.base_url:
            raise HTTPException(503, f"{self.service} service unavailable")
        suffix = request.url.path.removeprefix("/v1/platform")
        url = f"{self.base_url}/internal/platform-admin{suffix}"
        headers = {
            **thor_commerce_service_headers(),
            "X-Platform-Tenant-ID": platform_tenant_id,
        }
        content_type = request.headers.get("content-type")
        if content_type:
            headers["content-type"] = content_type
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT, trust_env=False) as client:
                upstream = await client.request(
                    request.method, url, params=request.query_params,
                    content=await request.body(), headers=headers)
        except httpx.HTTPError as exc:
            log.error("%s admin RPC failed: %s %s", self.service, url, exc)
            raise HTTPException(503, f"{self.service} service unavailable") from exc
        response_headers = {}
        for key in ("content-disposition", "etag", "last-modified"):
            if key in upstream.headers:
                response_headers[key] = upstream.headers[key]
        return Response(content=upstream.content, status_code=upstream.status_code,
                        media_type=upstream.headers.get("content-type"),
                        headers=response_headers)

    async def forward_provider_webhook(self, request: Request) -> Response:
        """Forward a signed provider callback with exact body bytes.

        Provider signatures cover the original body and provider-specific
        headers.  This transport intentionally does not read/re-encode JSON and
        does not require a platform-admin JWT; the Order owner performs the
        signature verification and business update.
        """
        if not self.base_url:
            raise HTTPException(503, f"{self.service} service unavailable")
        suffix = request.url.path.removeprefix("/v1/platform")
        url = f"{self.base_url}/internal/platform-admin{suffix}"
        headers = thor_commerce_service_headers()
        # Preserve only the provider headers needed for signature verification.
        # A deny-list would also forward hop-by-hop/request-smuggling headers
        # added by an untrusted caller.
        allowed = {
            "content-type", "stripe-signature", "x-signature-sha256",
            "x-webhook-signature", "x-payout-provider",
        }
        for key, value in request.headers.items():
            lowered = key.lower()
            if lowered not in allowed and not lowered.startswith("paypal-"):
                continue
            headers[key] = value
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT, trust_env=False) as client:
                upstream = await client.request(
                    request.method, url, content=await request.body(),
                    headers=headers)
        except httpx.HTTPError as exc:
            log.error("%s provider webhook RPC failed: %s %s",
                      self.service, url, exc)
            raise HTTPException(503, f"{self.service} service unavailable") from exc
        response_headers = {}
        for key in ("content-disposition", "etag", "last-modified"):
            if key in upstream.headers:
                response_headers[key] = upstream.headers[key]
        return Response(content=upstream.content, status_code=upstream.status_code,
                        media_type=upstream.headers.get("content-type"),
                        headers=response_headers)

    async def request_json(self, method: str, path: str, *,
                           params: dict | None = None,
                           json: dict | None = None) -> dict:
        """Small JSON RPC used by aggregate platform views."""
        if not self.base_url:
            raise HTTPException(503, f"{self.service} service unavailable")
        url = f"{self.base_url}{path}"
        headers = thor_commerce_service_headers()
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT, trust_env=False) as client:
                response = await client.request(
                    method, url, params=params, json=json,
                    headers=headers)
        except httpx.HTTPError as exc:
            raise HTTPException(
                503, f"{self.service} service unavailable") from exc
        if response.status_code >= 500:
            raise HTTPException(503, f"{self.service} service error")
        if response.status_code >= 400:
            detail = response.json().get("detail", response.text)
            raise HTTPException(response.status_code, detail)
        return response.json() if response.content else {}


catalog_admin_client = CommerceAdminClient("catalog", "CATALOG_SERVICE_URL")
order_admin_client = CommerceAdminClient("order", "ORDER_SERVICE_URL")
erp_admin_client = CommerceAdminClient("erp", "ERP_SERVICE_URL")
