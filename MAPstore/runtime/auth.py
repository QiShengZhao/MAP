"""Stateless authentication for independently deployed shop services.

The platform signs short-lived access JWTs.  Shop services verify the signature
and the shared Redis revocation marker locally; they never query platform ORM
tables or receive platform database credentials.
"""
from __future__ import annotations

from dataclasses import dataclass

import jwt as pyjwt
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.infra.redis_client import get_redis
from app.security.access_denial import is_platform_admin_denied, is_user_denied
from app.security.jwt_keys import verify

_bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class AuthContext:
    user_id: str
    tenant_id: str
    role: str
    jti: str = ""
    is_platform_admin: bool = False
    actor_kind: str = "user"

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
