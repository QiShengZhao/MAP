"""Optional Commerce→Thor agent integration with three registered HTTP calls."""
from __future__ import annotations

from fastapi import HTTPException

from MAPstore.core.service_credentials import commerce_thor_connector_headers
from MAPstore.runtime.service_client import CommerceServiceClient


_ENDPOINTS = frozenset({
    ("POST", "/internal/agent/assertions/verify"),
    ("POST", "/internal/agent/resolve"),
    ("POST", "/internal/platform/usage-records"),
})


class ThorAgentConnector(CommerceServiceClient):
    """Carries no human/shop authority or in-process Thor dependencies."""

    url_setting = "THOR_PLATFORM_SERVICE_URL"

    def _credential_headers(self) -> dict[str, str]:
        return commerce_thor_connector_headers()

    async def _call(self, method: str, path: str, **kwargs) -> dict:
        if (method.upper(), path) not in _ENDPOINTS:
            raise HTTPException(403, "unregistered Thor agent connector operation")
        return await super()._call(method, path, **kwargs)

    async def verify_agent_assertion(self, token: str) -> dict:
        if not token:
            raise HTTPException(401, "missing agent assertion")
        claims = await self._call(
            "POST", "/internal/agent/assertions/verify", json={"token": token})
        if (not isinstance(claims, dict) or claims.get("typ") != "mcp_agent"
                or any(not isinstance(claims.get(key), str) or not claims[key]
                       for key in ("sub", "tid", "jti", "role"))
                or not isinstance(claims.get("scopes"), list)
                or any(not isinstance(scope, str) or not scope for scope in claims["scopes"])
                or type(claims.get("exp")) is not int):
            raise HTTPException(502, "Thor returned an invalid agent assertion DTO")
        return claims

    async def resolve_agent_account(self, account_id: str) -> dict:
        if not isinstance(account_id, str) or not account_id.strip():
            raise HTTPException(401, "missing agent account id")
        identity = await self._call(
            "POST", "/internal/agent/resolve",
            headers={"X-Agent-Account-Id": account_id}, json={})
        if (not isinstance(identity, dict) or identity.get("id") != account_id
                or any(not isinstance(identity.get(key), str) or not identity[key]
                       for key in ("tenant_id", "role"))
                or not isinstance(identity.get("scopes"), list)
                or any(not isinstance(scope, str) or not scope for scope in identity["scopes"])):
            raise HTTPException(502, "Thor returned an invalid agent account DTO")
        return identity

    async def record_usage(self, payload: dict, db=None) -> bool:
        del db
        response = await self._call(
            "POST", "/internal/platform/usage-records", json=payload)
        if response.get("ok") is not True:
            raise HTTPException(502, "Thor returned an invalid usage receipt DTO")
        return True


thor_agent_connector = ThorAgentConnector()
