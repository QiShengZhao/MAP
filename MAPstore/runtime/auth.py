"""Commerce service authentication and authorization context construction.

Commerce access JWTs are checked locally for signature and audience, then every
request asks the Commerce identity owner to verify current membership, account
state, and revocation. Agent assertions use an optional, narrowly credentialed
Thor connector and are never accepted as human access tokens.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

import jwt as pyjwt
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from MAPstore.runtime.identity_client import resolve_commerce_identity

_bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class AuthContext:
    user_id: str
    tenant_id: str
    role: str
    jti: str = ""
    is_platform_admin: bool = False
    actor_kind: str = "user"
    # MCP service accounts carry a bounded capability list.  Human owner/admin
    # sessions intentionally keep this empty and are authorized by role.
    scopes: tuple[str, ...] = ()
    account_type: str = ""
    store_access: bool = False

    @property
    def tenant_role(self) -> str:
        return self.role

    @property
    def is_admin(self) -> bool:
        return self.role in {"owner", "admin"}


async def get_auth(
    request: Request,
    cred: HTTPAuthorizationCredentials | None = Depends(_bearer),
    _legacy_db=None,
) -> AuthContext:
    """Verify a Commerce access token and resolve its live Commerce authority."""
    if cred is None:
        raise HTTPException(401, "missing bearer token",
                            headers={"WWW-Authenticate": "Bearer"})
    identity = await resolve_commerce_identity(
        cred.credentials,
        client=getattr(request.app.state, "commerce_identity_http_client", None),
    )
    context = AuthContext(
        user_id=identity["user_id"], tenant_id=identity["tenant_id"],
        role=identity["role"], is_platform_admin=identity["commerce_admin"],
        actor_kind=identity["actor_kind"],
        account_type=identity["account_type"], store_access=identity["store_access"],
    )
    manager = identity["account_type"] == "platform_manager"
    path = request.url.path
    review_download = request.method == "GET" and re.fullmatch(
        r"/v1/erp/products/[^/]+/compliance-files/[^/]+", path)
    if path.startswith("/v1/erp/") and manager and not review_download:
        raise HTTPException(403, "Commerce managers cannot operate store ERP")
    request.state.tenant_id = context.tenant_id
    request.state.user_id = context.user_id
    request.state.actor_kind = context.actor_kind
    return context


async def get_auth_optional(
    request: Request,
    cred: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> AuthContext | None:
    if cred is None:
        return None
    return await get_auth(request, cred)


async def get_mcp_auth(
        request: Request,
        cred: HTTPAuthorizationCredentials | None = None,
        _legacy_db=None,
) -> AuthContext:
    """Authenticate an MCP caller using a human JWT or signed agent assertion.

    The agent assertion is issued by the platform process for a configured
    account and is valid only briefly.  The Shop service additionally resolves
    that account across the authenticated internal boundary on every request,
    so revocation is effective immediately and a reusable secret never sits
    in an MCP-server configuration.
    """
    raw = request.headers.get("authorization", "")
    if raw.lower().startswith("bearer "):
        token = raw[7:].strip()
        try:
            unverified = pyjwt.decode(
                token, options={"verify_signature": False,
                                "verify_exp": False})
        except pyjwt.InvalidTokenError as exc:
            raise HTTPException(401, f"invalid token: {exc}") from exc
        if unverified.get("typ") == "access":
            return await get_auth(
                request,
                HTTPAuthorizationCredentials(scheme="Bearer",
                                             credentials=token),
                _legacy_db,
            )
        from MAPstore.runtime.thor_agent_connector import thor_agent_connector
        try:
            claims = await thor_agent_connector.verify_agent_assertion(token)
        except pyjwt.ExpiredSignatureError:
            raise HTTPException(401, "token expired") from None
        except pyjwt.InvalidTokenError as exc:
            raise HTTPException(401, f"invalid token: {exc}") from exc
        if claims.get("typ") != "mcp_agent":
            raise HTTPException(401, "wrong token type")
        identity = await thor_agent_connector.resolve_agent_account(
            str(claims.get("sub") or ""))
        if (str(identity.get("tenant_id") or "") != str(claims.get("tid") or "") or
                str(identity.get("role") or "") != str(claims.get("role") or "") or
                sorted(str(scope) for scope in (identity.get("scopes") or [])) !=
                sorted(str(scope) for scope in (claims.get("scopes") or []))):
            raise HTTPException(401, "agent account assertion is stale")
        context = AuthContext(
            user_id=str(identity.get("id") or ""),
            tenant_id=str(identity.get("tenant_id") or ""),
            role=str(identity.get("role") or "member"),
            jti=str(claims.get("jti") or ""),
            actor_kind="agent",
            scopes=tuple(str(scope) for scope in (identity.get("scopes") or [])),
        )
        if not context.user_id or not context.tenant_id:
            raise HTTPException(401, "invalid agent account")
        request.state.tenant_id = context.tenant_id
        request.state.user_id = context.user_id
        request.state.actor_kind = context.actor_kind
        return context
    if not raw:
        raise HTTPException(401, "missing bearer token",
                            headers={"WWW-Authenticate": "Bearer"})
    raise HTTPException(401, "invalid authorization header",
                        headers={"WWW-Authenticate": "Bearer"})


def require_role(*roles: str):
    allowed = frozenset(roles)

    async def _check(auth: AuthContext = Depends(get_auth)) -> AuthContext:
        if auth.role not in allowed:
            raise HTTPException(403, f"requires role: {roles}")
        return auth

    return _check


def require_admin(auth: AuthContext = Depends(get_auth)) -> AuthContext:
    if not auth.is_admin:
        raise HTTPException(403, "admin role required")
    return auth
