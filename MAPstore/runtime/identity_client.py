"""Commerce identity RPC for live authorization checks in service processes."""
from __future__ import annotations

from urllib.parse import quote, urlsplit

import httpx
from fastapi import HTTPException
import jwt
from pydantic import ValidationError

from MAPstore.core.config import settings
from MAPstore.core.service_credentials import commerce_internal_service_headers
from MAPstore.identity.dto import (ErpIdentityDTO, MemberFactsDTO,
                                  PlatformTenantDTO, TenantBriefDTO, UserBriefDTO)
from MAPstore.identity.tokens import (CommerceTokenConfigError,
                                      verify_access)


_TIMEOUT = httpx.Timeout(4.0, connect=1.0)
_ACCOUNT_TYPES = {"platform_manager", "self_operated", "merchant"}


def _identity_url() -> str:
    value = str(settings.COMMERCE_IDENTITY_URL or "").strip().rstrip("/")
    try:
        parsed = urlsplit(value)
        hostname, port = parsed.hostname, parsed.port
    except ValueError:
        raise HTTPException(503, "Commerce identity authority unavailable") from None
    if (parsed.scheme not in {"http", "https"} or not parsed.netloc
            or not hostname or port == 0 or parsed.username or parsed.password
            or parsed.path or parsed.query or parsed.fragment):
        raise HTTPException(503, "Commerce identity authority unavailable")
    return value


def _validated_payload(payload: object) -> dict:
    if not isinstance(payload, dict):
        raise HTTPException(503, "Commerce identity response invalid")
    required_strings = ("user_id", "tenant_id", "role", "account_type", "actor_kind")
    if any(not isinstance(payload.get(key), str) or not payload[key].strip()
           for key in required_strings):
        raise HTTPException(503, "Commerce identity response invalid")
    if (payload["account_type"] not in _ACCOUNT_TYPES
            or payload["actor_kind"] != "user"
            or type(payload.get("commerce_admin")) is not bool
            or type(payload.get("store_access")) is not bool):
        raise HTTPException(503, "Commerce identity response invalid")
    if payload["commerce_admin"] != (payload["account_type"] == "platform_manager"):
        raise HTTPException(503, "Commerce identity response invalid")
    if payload["store_access"] == payload["commerce_admin"]:
        raise HTTPException(503, "Commerce identity response invalid")
    return payload


def _verify_local_token(token: str) -> dict:
    try:
        return verify_access(token)
    except CommerceTokenConfigError as exc:
        raise HTTPException(503, "Commerce token authority unavailable") from exc
    except jwt.InvalidTokenError as exc:
        raise HTTPException(401, "invalid Commerce access token") from exc


def _compare_authorization(claims: dict, identity: dict) -> None:
    if (claims["sub"] != identity["user_id"]
            or claims["tid"] != identity["tenant_id"]
            or claims["role"] != identity["role"]
            or claims["commerce_admin"] != identity["commerce_admin"]):
        raise HTTPException(403, "Commerce identity context is stale")


async def _request_identity(token: str, *, client: httpx.AsyncClient | None) -> dict:
    url = _identity_url() + "/v1/auth/validate"
    try:
        if client is not None:
            response = await client.get(
                url, headers={"Authorization": f"Bearer {token}"},
                timeout=_TIMEOUT,
            )
        else:
            async with httpx.AsyncClient(timeout=_TIMEOUT, trust_env=False,
                                         follow_redirects=False) as local_client:
                response = await local_client.get(
                    url, headers={"Authorization": f"Bearer {token}"})
    except httpx.HTTPError as exc:
        raise HTTPException(503, "Commerce identity authority unavailable") from exc
    if response.status_code in {401, 403}:
        raise HTTPException(response.status_code, "Commerce identity rejected token")
    if response.status_code >= 500:
        raise HTTPException(503, "Commerce identity authority unavailable")
    if response.status_code != 200:
        raise HTTPException(503, "Commerce identity response invalid")
    try:
        payload = response.json()
    except ValueError as exc:
        raise HTTPException(503, "Commerce identity response invalid") from exc
    return _validated_payload(payload)


async def resolve_commerce_identity(token: str, *,
                                    client: httpx.AsyncClient | None = None) -> dict:
    """Verify Commerce JWT locally, then require current identity/revocation state."""
    claims = _verify_local_token(token)
    identity = await _request_identity(token, client=client)
    _compare_authorization(claims, identity)
    return identity


class CommerceIdentityOwnerClient:
    """HTTP-only Commerce identity facts, authenticated with Commerce credentials.

    The optional db arguments preserve caller signatures; no local DB fallback
    or another application's identity authority is used.
    """

    def __init__(self, *, client: httpx.AsyncClient | None = None):
        self.client = client

    async def _get(self, path: str, dto_type, **kwargs) -> dict:
        url = _identity_url() + "/internal/identity" + path
        headers = commerce_internal_service_headers()
        try:
            if self.client is not None:
                response = await self.client.get(url, headers=headers, timeout=_TIMEOUT,
                                                 follow_redirects=False, **kwargs)
            else:
                async with httpx.AsyncClient(timeout=_TIMEOUT, trust_env=False,
                                             follow_redirects=False) as client:
                    response = await client.get(url, headers=headers, **kwargs)
        except httpx.HTTPError:
            raise HTTPException(503, "Commerce identity authority unavailable") from None
        if response.status_code in {401, 403, 404, 409}:
            raise HTTPException(response.status_code, "Commerce identity rejected owner lookup")
        if response.status_code != 200:
            raise HTTPException(503, "Commerce identity authority unavailable")
        try:
            return dto_type.model_validate(response.json()).model_dump()
        except (ValueError, ValidationError):
            raise HTTPException(503, "Commerce identity response invalid") from None

    async def platform_tenant_id(self, db=None) -> str:
        return (await self._get("/tenant", PlatformTenantDTO))["tenant_id"]

    async def tenant_brief(self, tenant_id: str) -> dict:
        if not tenant_id:
            return dict(id="", name="", slug="", commerce_kind="", exists=False)
        facts = await self._get(f"/tenants/{quote(tenant_id, safe='')}", TenantBriefDTO)
        if facts["id"] != tenant_id:
            raise HTTPException(503, "Commerce identity response invalid")
        return facts

    async def user_brief(self, user_id: str, db=None) -> dict:
        if not user_id:
            return dict(id="", email="", display_name="", is_commerce_admin=False,
                        exists=False, disabled=False)
        facts = await self._get(f"/users/{quote(user_id, safe='')}", UserBriefDTO)
        if facts["id"] != user_id:
            raise HTTPException(503, "Commerce identity response invalid")
        return facts

    async def erp_identity(self, user_id: str, tenant_id: str, db=None,
                           *, enforce_scope: bool = True) -> dict:
        if not user_id or not tenant_id or type(enforce_scope) is not bool:
            raise HTTPException(403, "Commerce actor context is required")
        facts = await self._get("/erp-identity", ErpIdentityDTO,
                                params=dict(user_id=user_id, tenant_id=tenant_id,
                                            enforce_scope=enforce_scope))
        if (facts["user_id"] != user_id or facts["tenant_id"] != tenant_id
                or (enforce_scope and facts["account_type"] != "platform_manager" and not facts["store_access"])):
            raise HTTPException(503, "Commerce identity response invalid")
        return facts

    async def member_facts(self, tenant_id: str, user_id: str) -> dict:
        facts = await self._get(
            f"/tenants/{quote(tenant_id, safe='')}/members/{quote(user_id, safe='')}", MemberFactsDTO)
        if facts["tenant_id"] != tenant_id or facts["user_id"] != user_id:
            raise HTTPException(503, "Commerce identity response invalid")
        return facts


commerce_identity_owner_client = CommerceIdentityOwnerClient()
