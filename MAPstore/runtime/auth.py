"""Stateless authentication for independently deployed shop services.

The platform signs short-lived access JWTs.  Shop services verify the signature
and the shared Redis revocation marker locally; they never query platform ORM
tables or receive platform database credentials.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import re

import jwt as pyjwt
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from thor_platform.redis_client import get_redis
from thor.security.access_denial import is_platform_admin_denied, is_user_denied
from thor.security.jwt_keys import verify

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
    """Verify a platform access token without opening a platform DB session."""
    if cred is None:
        raise HTTPException(401, "missing bearer token",
                            headers={"WWW-Authenticate": "Bearer"})
    try:
        claims = verify(cred.credentials)
    except pyjwt.ExpiredSignatureError:
        raise HTTPException(401, "token expired")
    except pyjwt.InvalidTokenError as exc:
        raise HTTPException(401, f"invalid token: {exc}")
    if claims.get("typ") != "access":
        raise HTTPException(401, "wrong token type")
    required = ("sub", "tid", "jti", "role")
    if any(not claims.get(name) for name in required):
        raise HTTPException(401, "token missing shop authorization claims")
    redis = await get_redis()
    if await redis.exists(f"jwt:revoked:{claims['jti']}"):
        raise HTTPException(401, "token revoked")
    if await is_user_denied(redis, claims["sub"]):
        raise HTTPException(403, "account disabled")
    context = AuthContext(
        user_id=str(claims["sub"]), tenant_id=str(claims["tid"]),
        role=str(claims["role"]), jti=str(claims["jti"]),
        is_platform_admin=(bool(claims.get("padm")) and not
                           await is_platform_admin_denied(redis, claims["sub"])),
    )
    # Tenant ERP operations and the operator desk resolve current membership
    # and account kind with Platform. Failure is closed; cached JWT roles alone
    # cannot restore removed memberships or blend governance with store work.
    path = request.url.path
    if path.startswith(("/v1/erp/", "/v1/support/", "/v1/shop/catalog-admin/")):
        from thor.platform.infra.service_client import platform_client
        legacy_support = path.startswith("/v1/support/") and not path.startswith("/v1/support/desk/")
        identity = await platform_client.erp_identity(context.user_id, context.tenant_id,
                                                      enforce_scope=not legacy_support)
        manager = identity["account_type"] == "platform_manager"
        if manager and not context.is_platform_admin:
            raise HTTPException(403, "platform management session is revoked or stale")
        review_download = request.method == "GET" and re.fullmatch(
            r"/v1/erp/products/[^/]+/compliance-files/[^/]+", path)
        if path.startswith("/v1/erp/") and manager and not review_download:
            raise HTTPException(403, "platform management accounts cannot operate stores")
        # A buyer may use a personal tenant, but a self-store operator must
        # never acquire seller privileges in that tenant through legacy APIs.
        role = identity["role"] if manager or identity["store_access"] else "member"
        context = replace(context, role=role, is_platform_admin=manager)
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
            claims = verify(token)
        except pyjwt.ExpiredSignatureError:
            raise HTTPException(401, "token expired") from None
        except pyjwt.InvalidTokenError as exc:
            raise HTTPException(401, f"invalid token: {exc}") from exc
        if claims.get("typ") == "access":
            return await get_auth(
                request,
                HTTPAuthorizationCredentials(scheme="Bearer",
                                             credentials=token),
                _legacy_db,
            )
        if claims.get("typ") != "mcp_agent":
            raise HTTPException(401, "wrong token type")
        redis = await get_redis()
        if await redis.exists(f"jwt:revoked:{claims['jti']}"):
            raise HTTPException(401, "token revoked")
        from thor.platform.infra.service_client import platform_client
        identity = await platform_client.resolve_agent_account(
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
