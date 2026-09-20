"""依赖链：①JWT(kid 轮换) → ②TenantMember 校验 → ③Workspace 校验（RLS 兜底）。"""
import json
import logging
import hashlib
from dataclasses import dataclass

import jwt as pyjwt
from fastapi import Depends, HTTPException, Query, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from thor.domain.d5_roles import AgentServiceAccount, TENANT_ROLES
from thor.domain.models import (Run, Session, TenantMember, User, Workspace,
                               WorkspaceMember, now)
from thor_platform.db import get_db, set_tenant_context, tenant_session
from thor_platform.redis_client import get_redis
from thor.security.access_denial import is_platform_admin_denied, is_user_denied
from thor.security.jwt_keys import verify
from thor.security.passwords import hash_password, verify_password

log = logging.getLogger("api.deps")
_bearer = HTTPBearer(auto_error=False)


@dataclass
class AuthContext:
    user_id: str
    tenant_id: str
    role: str
    jti: str = ""
    is_platform_admin: bool = False
    # D5-4：审计必须能区分「人类用户」和「agent 服务账号」，不允许混同。
    actor_kind: str = "user"   # user / agent

    @property
    def tenant_role(self) -> str:
        return self.role

    @property
    def is_admin(self) -> bool:
        return self.role in ("owner", "admin")


def _hash_agent_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def get_agent_account(request: Request,
                            db: AsyncSession = Depends(get_db)) -> AuthContext:
    """agent 服务账号鉴权：读 ``X-Agent-Token``，按哈希反查账号并设置租户上下文。

    默认最小权限：agent 账号只能拿到它声明的那一个角色，不继承 owner/admin
    的隐含能力；调用方若要更细的 scope 校验，用返回的 ``role`` 再收窄。
    """
    token = request.headers.get("X-Agent-Token", "").strip()
    if not token:
        raise HTTPException(401, "missing agent token")
    acct = await db.scalar(select(AgentServiceAccount).where(
        AgentServiceAccount.token_hash == _hash_agent_token(token),
        AgentServiceAccount.active.is_(True)))
    if acct is None:
        raise HTTPException(401, "invalid agent token")
    await set_tenant_context(db, acct.tenant_id)
    acct.last_used_at = now()
    await db.flush()
    ctx = AuthContext(user_id=acct.id, tenant_id=acct.tenant_id,
                      role=acct.role, actor_kind="agent")
    request.state.tenant_id = ctx.tenant_id
    request.state.user_id = ctx.user_id
    request.state.actor_kind = "agent"
    return ctx


async def get_auth(request: Request,
                   cred: HTTPAuthorizationCredentials = Depends(_bearer),
                   db: AsyncSession = Depends(get_db)) -> AuthContext:
    if cred is None:
        raise HTTPException(401, "missing bearer token",
                            headers={"WWW-Authenticate": "Bearer"})
    try:
        claims = verify(cred.credentials)
    except pyjwt.ExpiredSignatureError:
        raise HTTPException(401, "token expired")
    except pyjwt.InvalidTokenError as e:
        raise HTTPException(401, f"invalid token: {e}")

    if claims.get("typ") != "access":
        raise HTTPException(401, "wrong token type")

    await set_tenant_context(db, claims["tid"])
    r = await get_redis()
    if await r.exists(f"jwt:revoked:{claims['jti']}"):
        raise HTTPException(401, "token revoked")
    if await is_user_denied(r, claims["sub"]):
        raise HTTPException(403, "account disabled")

    member = await db.scalar(select(TenantMember).where(
        TenantMember.tenant_id == claims["tid"],
        TenantMember.user_id == claims["sub"]))
    if not member:
        raise HTTPException(403, "not a member of this tenant")

    # 被平台管理员禁用的用户：所有 API 一律拒绝
    user = await db.get(User, claims["sub"])
    if user and user.disabled_at is not None:
        raise HTTPException(403, "account disabled")

    ctx = AuthContext(user_id=claims["sub"], tenant_id=claims["tid"],
                      role=member.role, jti=claims["jti"],
                      is_platform_admin=(bool(claims.get("padm")) and bool(user and user.is_platform_admin) and not
                                         await is_platform_admin_denied(
                                             r, claims["sub"])))
    request.state.tenant_id = ctx.tenant_id
    request.state.user_id = ctx.user_id
    return ctx


async def get_auth_sse(token: str = Query(...), db: AsyncSession = Depends(get_db)) -> AuthContext:
    try:
        claims = verify(token)
    except pyjwt.InvalidTokenError:
        raise HTTPException(401, "invalid token")
    if claims.get("typ") != "access":
        raise HTTPException(401, "wrong token type")
    await set_tenant_context(db, claims["tid"])
    r = await get_redis()
    if await r.exists(f"jwt:revoked:{claims['jti']}"):
        raise HTTPException(401, "token revoked")
    if await is_user_denied(r, claims["sub"]):
        raise HTTPException(403, "account disabled")
    member = await db.scalar(select(TenantMember).where(
        TenantMember.tenant_id == claims["tid"],
        TenantMember.user_id == claims["sub"]))
    if not member:
        raise HTTPException(403, "not a member of this tenant")
    user = await db.get(User, claims["sub"])
    if user and user.disabled_at is not None:
        raise HTTPException(403, "account disabled")
    return AuthContext(
        user_id=claims["sub"], tenant_id=claims["tid"], role=member.role,
        jti=claims["jti"],
        is_platform_admin=(bool(claims.get("padm")) and bool(user and user.is_platform_admin) and not
                           await is_platform_admin_denied(r, claims["sub"])),
    )


async def get_tenant_db(auth: AuthContext = Depends(get_auth)):
    async with tenant_session(auth.tenant_id) as db:
        yield db


def require_role(*roles: str):
    async def _check(auth: AuthContext = Depends(get_auth)) -> AuthContext:
        if auth.role not in roles:
            raise HTTPException(403, f"requires role: {roles}")
        return auth
    return _check


def require_admin(auth: AuthContext = Depends(get_auth)) -> AuthContext:
    if not auth.is_admin:
        raise HTTPException(403, "admin role required")
    return auth


def require_platform_admin(auth: AuthContext = Depends(get_auth)) -> AuthContext:
    """平台级管理接口准入：仅 JWT 带 padm 声明的平台管理员（跨租户数据）"""
    if not auth.is_platform_admin:
        raise HTTPException(403, "platform admin required")
    return auth


async def get_tenant_allowed_models(tenant_id: str) -> list:
    """租户模型白名单（Tenant.settings.allowed_models），Redis 30s 缓存；
    未配置/为空列表视为不限制。供 ModelRouter 运行期兜底校验。"""
    from thor.domain.models import Tenant
    from thor_platform.db import SessionLocal
    r = await get_redis()
    key = f"model:allowlist:{tenant_id}"
    cached = await r.get(key)
    if cached is not None:
        return json.loads(cached)
    async with SessionLocal() as db:
        t = await db.get(Tenant, tenant_id)
        allowed = (t.settings or {}).get("allowed_models") if t else None
        allowed = list(allowed) if allowed else []
    await r.set(key, json.dumps(allowed), ex=30)
    return allowed


async def check_workspace(workspace_id: str, auth: AuthContext,
                          db: AsyncSession) -> Workspace:
    ws = await db.scalar(select(Workspace).where(
        Workspace.id == workspace_id,
        Workspace.tenant_id == auth.tenant_id))
    if not ws:
        raise HTTPException(404, "workspace not found")
    if auth.role != "owner" and not auth.is_admin:
        wm = await db.scalar(select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.user_id == auth.user_id))
        if not wm:
            raise HTTPException(403, "no access to this workspace")
    return ws


async def check_session_access(session_id: str, auth: AuthContext,
                               db: AsyncSession) -> Session:
    """Resolve a session only when the caller can access its workspace.

    Tenant RLS is necessary but not sufficient: ordinary tenant members may
    belong to different private workspaces.  Return 404 for both absence and
    denied membership so opaque IDs cannot be used as an enumeration oracle.
    """
    session = await db.scalar(select(Session).where(
        Session.id == session_id,
        Session.tenant_id == auth.tenant_id,
    ))
    if session is None:
        raise HTTPException(404, "session not found")
    try:
        await check_workspace(session.workspace_id, auth, db)
    except HTTPException as exc:
        if exc.status_code in (403, 404):
            raise HTTPException(404, "session not found") from exc
        raise
    return session


async def check_run_access(run_id: str, auth: AuthContext,
                           db: AsyncSession) -> Run:
    """Resolve a run through its owning session/workspace boundary."""
    run = await db.scalar(select(Run).where(
        Run.id == run_id,
        Run.tenant_id == auth.tenant_id,
    ))
    if run is None:
        raise HTTPException(404, "run not found")
    try:
        await check_session_access(run.session_id, auth, db)
    except HTTPException as exc:
        if exc.status_code == 404:
            raise HTTPException(404, "run not found") from exc
        raise
    return run


async def get_auth_optional(
        request: Request,
        cred: HTTPAuthorizationCredentials = Depends(_bearer),
        db: AsyncSession = Depends(get_db)) -> AuthContext | None:
    """已登录返回 AuthContext，未带凭据返回 None（访客下单等公开入口用）。

    带了凭据但无效仍然拒绝——不能让过期 token 被当成访客悄悄放行。
    """
    if cred is None:
        return None
    return await get_auth(request, cred, db)


# 兼容旧代码
def create_token(user_id: str) -> str:
    from thor.security.jwt_keys import issue_access
    return issue_access(user_id, "", "")


def decode_token(token: str) -> str:
    return verify(token)["sub"]
