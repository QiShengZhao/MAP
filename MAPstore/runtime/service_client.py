"""Commerce-owned HTTP transport for internal service DTO clients."""
from __future__ import annotations

import asyncio
import logging

import httpx
from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder

from MAPstore.core.config import settings
from MAPstore.core.service_credentials import (
    commerce_internal_service_headers, commerce_thor_rpc_headers,
    COMMERCE_THOR_RPC_CREDENTIALS)

log = logging.getLogger("commerce.service_client")
_TIMEOUT = httpx.Timeout(5.0, connect=2.0)
_READ_RETRY_DELAY = 0.2


class CommerceServiceClient:
    """Authenticated HTTP-only client; no remote URL means fail closed."""

    url_setting: str = ""
    request_timeout: httpx.Timeout = _TIMEOUT

    @property
    def base_url(self) -> str:
        return (getattr(settings, self.url_setting, "") or "").rstrip("/")

    @property
    def remote(self) -> bool:
        return bool(self.base_url)

    def _credential_headers(self) -> dict[str, str]:
        if self.url_setting == "THOR_PLATFORM_SERVICE_URL":
            raise HTTPException(403, "Unregistered Commerce Thor RPC scope")
        return commerce_internal_service_headers()

    async def _call(self, method: str, path: str, **kwargs) -> dict:
        if not self.base_url:
            raise HTTPException(503, "Commerce upstream service URL unavailable")
        if (self.url_setting == "THOR_PLATFORM_SERVICE_URL"
                and (method.upper(), path) in COMMERCE_THOR_RPC_CREDENTIALS):
            credentials = commerce_thor_rpc_headers(method, path)
        else:
            credentials = self._credential_headers()
        headers = httpx.Headers(kwargs.pop("headers", {}) or {})
        if "x-internal-token" in headers or "x-service-identity" in headers:
            raise HTTPException(403, "caller service credential override denied")
        headers.update(credentials)
        if "json" in kwargs:
            kwargs["json"] = jsonable_encoder(kwargs["json"])
        attempts = 2 if method.upper() in {"GET", "HEAD"} else 1
        response = None
        for attempt in range(attempts):
            try:
                async with httpx.AsyncClient(timeout=self.request_timeout, trust_env=False) as client:
                    response = await client.request(
                        method, f"{self.base_url}{path}", headers=headers, **kwargs)
            except httpx.HTTPError as exc:
                if attempt + 1 < attempts:
                    log.warning("Commerce RPC read failed; retrying %s %s (%s)",
                                method, path, exc)
                    await asyncio.sleep(_READ_RETRY_DELAY)
                    continue
                log.error("Commerce RPC failed: %s %s (%s)", method, path, exc)
                raise HTTPException(503, "Commerce upstream service unavailable") from exc
            if response.status_code >= 500 and attempt + 1 < attempts:
                await asyncio.sleep(_READ_RETRY_DELAY)
                continue
            break
        assert response is not None
        if response.status_code >= 500:
            raise HTTPException(503, "Commerce upstream service error")
        if response.status_code >= 400:
            detail = (response.json().get("detail", response.text)
                      if response.content else response.text)
            raise HTTPException(response.status_code, detail)
        return response.json() if response.content else {}
